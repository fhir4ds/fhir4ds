/**
 * ComposeEditor: the composer box (plan §6.9, Amendment 4 "one canvas") —
 * the shared node surface of `@fhir4ds/compose-ui` (R21 as corrected by
 * R24). Internal: apps mount `ComposePane`, which renders this box.
 *
 * A composition is a flat list of nodes; every node is a View or a Query
 * and nothing else. The `tabs` slot (the viewing room's `ComposeTabStrip`)
 * sits at the top of the box; an app that lists its nodes elsewhere (the
 * Cleanroom's Views drawer) mounts none, and the box starts at the node
 * bar. Any node runs when it is active; there is no primary and no Run
 * button (Amendment 3): the app re-runs when the active node changes or the
 * text is edited, and reports the run in the results footer. Nothing
 * mechanical lives here — no run line, no steps, no counters; they are in
 * the SQL tab ("How this ran").
 *
 * The active node's bar: its label (the table name the SQL references — a
 * sql-name, or an inline invalid state that blocks the commit), the app's
 * own addition (`nodeBarExtra`: the Cleanroom's per-View source selector),
 * and for a Query its dependencies as BADGES (`<Kind> <label>`, each with
 * its own remove control — R22), a "Depends on" multi-select that writes
 * the same `dependsOn`, and a SQL | JSON switch: the SQL editor holds its
 * body; the JSON editor holds the REAL Library (R19,
 * `web/shared/compose/queryLibrary.ts`). Export gives the Bundle of the
 * ACTIVE node.
 *
 * Every edit is committed by re-serialising the WHOLE document through
 * `onChange`, so the app's one source of truth, its dirty guard and its
 * auto-recalculation all keep working unchanged. The picker and a Query's
 * JSON tab are one field: both write `dependsOn` through the same commit.
 *
 * Editing is LENIENT: a label that is mid-word, or a node whose JSON is not
 * valid yet, stays editable. Validation happens when the composition runs
 * (in the app's transport), where problems are reported as diagnostics.
 */

import { forwardRef, useEffect, useMemo, useImperativeHandle, useRef, useState, type ReactNode, type Ref } from "react";
import { createPortal } from "react-dom";
import Editor from "@monaco-editor/react";
import {
  composeBundleFileName,
  composeNodeBundle,
  dependencyBadgeKind,
  isQueryNode,
  isViewNode,
  migrateComposeDocument,
  newComposeQuery,
  newComposeView,
  nodeLabelProblem,
  renameComposeNode,
  serializeComposeDocument,
  type ComposeDocument,
  type ComposeNode,
} from "../../shared/compose/composeDocument";
import { NODE_KIND_LABEL, type NodeKind } from "../../shared/compose/composeStatus";
import type { NodeTarget } from "../../shared/compose/composeSteps";
import { getPortalHost } from "../../shared/compose/portalHost";
import { moreLabel, windowPicker } from "../../shared/compose/pickerWindow";
import { applyQueryLibrary, badgeFocusTarget, decodeQueryLibrary, queryLibraryJson } from "../../shared/compose/queryLibrary";
import {
  dropNodeEditorDraft,
  emptyNodeEditorDrafts,
  nodeEditorKey,
  nodeEditorKeys,
  patchNodeEditorDraft,
  reconcileNodeEditorDrafts,
  type NodeEditorDraft,
} from "../../shared/compose/composeDrafts";
import { useAnchoredMenu } from "./useAnchoredMenu";
import type { ComposeEditorState } from "./types";

export interface ComposeEditorProps {
  /** The full composition document as text (the app's source of truth). */
  text: string;
  onChange: (nextText: string) => void;
  /** The open node, by label. `null` opens the LAST node — a migrated composition's former SQLQuery, a lifted sample's one View. */
  activeLabel: string | null;
  onActiveLabelChange: (label: string | null) => void;
  /** The active node changed: this is the node the next run targets. */
  onTargetChange: (target: NodeTarget) => void;
  /** Why composition is unavailable on this build, when it is (the composer is disabled and says so). */
  unavailable: string | null;
  /** The box's `flex` shorthand: its share of the pane, which the code | output boundary sets (R14). */
  editorFlex: string;
  /** The tab strip slot (the viewing room's `ComposeTabStrip`); an app that lists its nodes elsewhere mounts none. */
  tabs?: ReactNode;
  /** The app's own control(s) on the node bar, after the label (the Cleanroom's per-View source selector). */
  nodeBarExtra?: (node: ComposeNode) => ReactNode;
  /** Called after every render with the pane's editors (the app's test and focus hooks). */
  editorState?: (state: ComposeEditorState) => void;
  /**
   * The identity of the document the app loaded. A NEW value is a load: every per-node draft is
   * dropped, even when the new document uses the same node labels (REV-W-002). Apps that replace the
   * document must pass a value that changes per load; the pane's `resetKey` remount is not enough for
   * a re-load of the SAME sample, whose labels are identical by definition.
   *
   * REQUIRED (ARCH-031): it is the cache key drafts are held under, so an app that omitted it fell
   * back to one constant identity — silently re-opening the exact class REV-W-002 closed, with no
   * compile error to notice. A required prop makes the seam unbreakable by omission.
   */
  documentId: string;
}

/** What an app's "+" (a tab strip, a drawer's add buttons) calls to add a node. Each adds the node and opens it. */
export interface ComposeEditorHandle {
  addView(): void;
  addQuery(): void;
  /** A new Query opened on its JSON view: a Library pasted there becomes the Query. */
  addQueryFromLibrary(): void;
  /** Open the ACTIVE node's JSON view — an app's "paste a Library into the node I just added" path. */
  openJson(): void;
}

/** The JSON a node's editor tab shows: a View is its plain ViewDefinition; a Query is its `sql-query` Library (R19). */
export function nodeTabJson(node: ComposeNode, doc: ComposeDocument): string {
  return isQueryNode(node) ? queryLibraryJson(node, doc) : JSON.stringify(node.viewDefinition, null, 2);
}

/** The document as far as its SHAPE goes, ignoring validation problems; a persisted v2 document is read through the migration. */
export function parseComposeLeniently(text: string): ComposeDocument | null {
  try {
    return migrateComposeDocument(JSON.parse(text));
  } catch {
    return null;
  }
}

const kindOf = (node: ComposeNode): NodeKind => (isQueryNode(node) ? "query" : "view");
const isJsonObject = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);
const badgeKind = (label: string, nodes: ReadonlyArray<ComposeNode>) => dependencyBadgeKind(label, nodes, NODE_KIND_LABEL);
const labelProblem = nodeLabelProblem;
const BADGE = NODE_KIND_LABEL;

/** What this component needs of a Monaco editor instance (the hooks, the model). */
interface MonacoLike {
  getModel(): { dispose(): void } | null;
  getValue(): string;
  setValue(next: string): void;
}

export const ComposeEditor = forwardRef<ComposeEditorHandle, ComposeEditorProps>(function ComposeEditor(
  { text, onChange, activeLabel, onActiveLabelChange: setActive, onTargetChange, unavailable, editorFlex, tabs, nodeBarExtra, editorState, documentId },
  ref: Ref<ComposeEditorHandle>,
) {
  const doc = useMemo(() => parseComposeLeniently(text), [text]);
  const nodes = doc?.nodes ?? [];
  const wanted = activeLabel === null ? -1 : nodes.findIndex((n) => n.label === activeLabel);
  const activeIndex = nodes.length === 0 ? -1 : wanted >= 0 ? wanted : nodes.length - 1;
  const activeNode = activeIndex >= 0 ? nodes[activeIndex] : undefined;
  const disabled = !!unavailable;

  // The node a run targets is the open tab (owner, 2026-12-02: "it just
  // follows whichever tab is active"); nothing is stored beside the document.
  const hasDoc = doc !== null;
  useEffect(() => {
    if (hasDoc && activeIndex >= 0) onTargetChange({ kind: "node", index: activeIndex });
  }, [hasDoc, activeIndex]); // eslint-disable-line react-hooks/exhaustive-deps

  /**
   * Per-node editor state (JSON draft, its error, a pending label, the Query JSON view, the JSON
   * editor's mount counter), keyed by the NODE — never by its index — and emptied when the document
   * identity changes (REV-W-002; the rule and its tests live in shared/compose/composeDrafts.ts).
   */
  const documentIdentity = documentId;
  const nodeKeys = nodeEditorKeys(nodes);
  const nodeKeysKey = nodeKeys.join("\u0000");
  const [heldDrafts, setHeldDrafts] = useState(() => emptyNodeEditorDrafts(documentIdentity));
  const drafts = useMemo(
    () => reconcileNodeEditorDrafts(heldDrafts, documentIdentity, nodeKeys),
    [heldDrafts, documentIdentity, nodeKeysKey], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const keyOf = (index: number): string => nodeKeys[index] ?? `#${index}`;
  const draftOf = (index: number): NodeEditorDraft => drafts.byKey[keyOf(index)] ?? {};
  const writeDraft = (index: number, patch: Partial<NodeEditorDraft>) =>
    setHeldDrafts((prev) => patchNodeEditorDraft(reconcileNodeEditorDrafts(prev, documentIdentity, nodeKeys), keyOf(index), patch));
  const forgetDraft = (index: number) =>
    setHeldDrafts((prev) => dropNodeEditorDraft(reconcileNodeEditorDrafts(prev, documentIdentity, nodeKeys), keyOf(index)));
  /** The badge remove control that takes focus after a removal (R22): `[index, position]`, or `[index, null]` for the picker trigger. */
  const pendingBadgeFocus = useRef<[number, number | null] | null>(null);
  const badgeRemoveButtons = useRef<Array<HTMLButtonElement | null>>([]);
  const editors = useRef<Record<string, unknown>>({});

  const commit = (mutate: (d: ComposeDocument) => void, resetsDrafts = false) => {
    const current = parseComposeLeniently(text);
    if (!current) return;
    mutate(current);
    if (resetsDrafts) {
      setHeldDrafts(emptyNodeEditorDrafts(documentIdentity, nodeKeys));
    }
    onChange(serializeComposeDocument(current));
  };

  // Monaco models are global by path: when this editor goes (a sample load remounts it), its
  // models go too — the next composition's nodes start from their own text, never a stale model.
  useEffect(
    () => () => {
      for (const editor of Object.values(editors.current) as MonacoLike[]) editor.getModel()?.dispose();
      editors.current = {};
    },
    [],
  );

  /**
   * Where the mounted editors live, keyed by NODE LABEL: a label is stable for the life of a node, an
   * INDEX is not. `editors.current` (the object the apps hold) is re-derived from this map on every
   * render under the CURRENT indices — removing a node shifts every later node down one, and an
   * index-only map kept handing out the REMOVED node's disposed editor as the active one, so a write
   * through it went nowhere (T4c: the Cleanroom's "untick, remove, then edit the Query" left the
   * document untouched and the run reported the old SQL).
   */
  const byLabel = useRef<Record<string, unknown>>({});
  /**
   * A mount is not a render. `editorState` is published from an effect, so a Monaco editor that mounts
   * AFTER that effect keeps the apps' `activeEditor` hook pointing at the editor it replaced (a disposed
   * one, which reads "") until something else happens to re-render. Bumped only when a mount actually
   * changes a recording, so it settles.
   */
  const [, setEditorRevision] = useState(0);
  /** A mount is not a render: record the editor under its label AND under the index it has right now. */
  const expose = (index: number, label: string, which: "sql" | "json", editor: unknown) => {
    const key = which === "json" ? `${label}:json` : label;
    const changed = byLabel.current[key] !== editor;
    byLabel.current[key] = editor;
    editors.current[which === "json" ? `node:${index}:json` : `node:${index}`] = editor;
    if (changed) setEditorRevision((n) => n + 1);
  };
  /**
   * Re-key the LIVE `editors.current` object from the labels (the apps hold a reference to it, so the
   * mutations are seen without a re-render) and drop the keys of nodes that are gone.
   */
  const republishEditors = (): Record<string, unknown> => {
    const keep = new Set<string>();
    nodes.forEach((n, i) => {
      const label = String(n.label);
      const own = byLabel.current[label];
      const json = byLabel.current[`${label}:json`];
      if (own) {
        editors.current[`node:${i}`] = own;
        keep.add(`node:${i}`);
      }
      if (json) {
        editors.current[`node:${i}:json`] = json;
        keep.add(`node:${i}:json`);
      }
    });
    for (const key of Object.keys(editors.current)) if (!keep.has(key)) delete editors.current[key];
    return editors.current;
  };

  // The app's editor hook (its tests, its focus handling) gets the ACTIVE editor after every render;
  // its document hook replaces the whole composition the way an edit would. The package writes no global.
  useEffect(() => {
    const editorsNow = republishEditors();
    editorState?.({
      editors: editorsNow,
      activeEditor: activeIndex >= 0 ? editorsNow[draftOf(activeIndex).json ? `node:${activeIndex}:json` : `node:${activeIndex}`] : undefined,
      setDocument: (next: string) => onChange(next),
      getDocument: () => text,
    });
  });

  const dropDraft = (index: number) => forgetDraft(index);

  const setNodeJson = (index: number, next: string) => {
    if (next === undefined) return;
    writeDraft(index, { text: next });
    let parsed: unknown;
    try {
      parsed = JSON.parse(next);
    } catch (e) {
      writeDraft(index, { text: next, error: `Not valid JSON yet: ${(e as Error).message}` });
      return;
    }
    if (!isJsonObject(parsed)) {
      writeDraft(index, { text: next, error: "Not a Library yet: a View or a Query is a JSON object." });
      return;
    }
    if (doc) {
      const node = doc.nodes[index];
      if (node && isQueryNode(node)) {
        // A Query's JSON is its Library (R19): decode it, or say why it cannot be — the draft stays either way.
        const decoded = decodeQueryLibrary(parsed, doc, node.label);
        if (!decoded.ok) {
          writeDraft(index, { text: next, error: `Not a Library this composer can read: ${decoded.problem}` });
          return;
        }
      }
    }
    // Valid: the draft is the document's now, so the error goes (the text stays until it commits).
    writeDraft(index, { text: next, error: undefined });
    commit((d) => {
      const node = d.nodes[index];
      if (!node) return;
      if (isQueryNode(node)) {
        // Re-decoded against the CURRENT document (the labels it names must exist now).
        const decoded = decodeQueryLibrary(parsed, d, node.label);
        if (!decoded.ok) return;
        applyQueryLibrary(d, node, decoded.value);
        // The open tab follows the node it was on, under a name the Library gave it.
        if (index === activeIndex) setActive(node.label);
      } else {
        node.viewDefinition = parsed;
      }
    });
  };

  /** A Query's SQL body: every change is the document's (as the SQLQuery tab's always was). */
  const setNodeSql = (index: number, next: string | undefined) => {
    if (next === undefined) return;
    commit((d) => {
      const node = d.nodes[index];
      if (isQueryNode(node)) node.sql = next;
    });
  };

  const renameNode = (index: number, label: string) => {
    commit((d) => {
      const node = d.nodes[index];
      if (!node) return;
      // ONE rename rule (RV-T4C-08): the shared model carries the label onto the
      // canonical and takes every Query that depends on this one with it.
      renameComposeNode(d, node, label);
    });
    // The open tab follows the node it was on, under its new name.
    if (index === activeIndex) setActive(label);
  };

  const onLabelInput = (index: number, label: string) => {
    const problem = labelProblem(label, nodes, index);
    if (problem) {
      writeDraft(index, { label });
      return;
    }
    if (draftOf(index).label !== undefined) writeDraft(index, { label: undefined });
    if (nodes[index].label !== label) renameNode(index, label);
  };

  /**
   * "Depends on": tick or untick one dependency of a Query — from the picker or from a badge (R22).
   * The badges, the picker and the JSON tab are ONE field: all write `dependsOn` here.
   */
  const setDependsOn = (index: number, label: string, on: boolean, removedIndex: number | null = null) => {
    commit((d) => {
      const node = d.nodes[index];
      if (!isQueryNode(node)) return;
      const has = node.dependsOn.includes(label);
      if (on && !has) node.dependsOn = [...node.dependsOn, label];
      if (!on && has) node.dependsOn = node.dependsOn.filter((l) => l !== label);
    });
    const query = nodes[index];
    if (removedIndex !== null) pendingBadgeFocus.current = [index, badgeFocusTarget(isQueryNode(query) ? query.dependsOn.length : 0, removedIndex)];
    // The JSON view under the edit shows the node's Library again. An INVALID draft is never thrown
    // away by the picker (the Amendment 6 draft rule): it stays, with its error.
    if (draftOf(index).error === undefined) dropDraft(index);
    writeDraft(index, { mount: (draftOf(index).mount ?? 0) + 1 });
  };

  // After a badge removal (R22): focus the next badge's remove control, else the previous one, else the picker.
  const activeDependsNode = activeIndex >= 0 ? nodes[activeIndex] : undefined;
  const activeDependsKey = activeDependsNode && isQueryNode(activeDependsNode) ? activeDependsNode.dependsOn.join("\n") : "";
  useEffect(() => {
    const pending = pendingBadgeFocus.current;
    if (!pending) return;
    pendingBadgeFocus.current = null;
    if (pending[0] !== activeIndex) return;
    if (pending[1] === null) dependsButton.current?.focus({ preventScroll: true });
    else badgeRemoveButtons.current[pending[1]]?.focus({ preventScroll: true });
  }, [activeDependsKey, activeIndex]);

  const removeNode = (index: number) => {
    commit((d) => {
      d.nodes.splice(index, 1);
    }, true);
    // The last node opens (a composition's entry is its last node).
    setActive(null);
  };

  // Adding a node (the tab strip's "+", or an app's drawer calling the handle) adds it, opens its tab (the app
  // then runs it); "from Library" opens the new Query on its JSON view: a Library pasted there becomes the Query.
  const addNode = (make: (existing: ReadonlyArray<ComposeNode>) => ComposeNode, onJsonView = false) => {
    const node = make(nodes);
    commit((d) => {
      d.nodes.push(node);
    }, true);
    setActive(node.label);
    // The new node's draft is keyed by the NODE (the index this render knows is the one it appends at).
    if (onJsonView) {
      setHeldDrafts((prev) =>
        patchNodeEditorDraft(reconcileNodeEditorDrafts(prev, documentIdentity, nodeKeys), nodeEditorKey(node), { json: true }),
      );
    }
  };
  useImperativeHandle(ref, () => ({
    addView: () => addNode(newComposeView),
    addQuery: () => addNode(newComposeQuery),
    addQueryFromLibrary: () => addNode(newComposeQuery, true),
    // The app asks for the JSON view of the node it just made active ("Add Query from
    // Library…": the paste lands in the Library view). Same switch the SQL | JSON buttons use.
    openJson: () => {
      if (activeIndex >= 0) writeDraft(activeIndex, { json: true });
    },
  }));

  const exportNode = () => {
    if (!doc || !activeNode) return;
    const bundle = JSON.stringify(composeNodeBundle(activeNode, doc), null, 2);
    const url = URL.createObjectURL(new Blob([bundle], { type: "application/fhir+json" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = composeBundleFileName(activeNode, doc);
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  // A persisted label the rules refuse is shown as invalid too (the run names it; the input says why).
  const pendingLabel = (index: number): string | undefined => draftOf(index).label;
  const labelProblemNow = activeNode ? labelProblem(pendingLabel(activeIndex) ?? activeNode.label, nodes, activeIndex) : null;

  const others = activeIndex >= 0 ? nodes.filter((_, j) => j !== activeIndex) : [];
  const activeQuery = activeNode && isQueryNode(activeNode) ? activeNode : null;
  const dependsButton = useRef<HTMLButtonElement | null>(null);
  const [dependsOpen, setDependsOpen] = useState(false);
  const [dependsSearch, setDependsSearch] = useState("");
  /** The picker lists a few nodes and a "+N more" row (R15); the row expands the rest, until the picker closes or the search changes. */
  const [dependsExpanded, setDependsExpanded] = useState(false);
  const dependsMenu = useAnchoredMenu(dependsOpen, dependsButton, "compose-depends-menu", () => setDependsOpen(false));
  useEffect(() => {
    if (!dependsOpen) {
      setDependsSearch("");
      setDependsExpanded(false);
    }
  }, [dependsOpen]);
  // The picker belongs to the node whose bar shows it.
  useEffect(() => setDependsOpen(false), [activeIndex]);
  const matches = (label: string) => dependsSearch === "" || label.toLowerCase().includes(dependsSearch.toLowerCase());
  const candidates = others.filter((o) => matches(String(o.label)));
  const pickerWindow = windowPicker(candidates, dependsExpanded);
  const visibleOthers = [...pickerWindow.shown];
  // A dependency that names no node any more (the node was removed or renamed): still ticked, so it
  // can be unticked here — the JSON view is not the only way out of a dangling label.
  const missing = activeQuery ? activeQuery.dependsOn.filter((label) => !nodes.some((n) => n.label === label) && matches(label)) : [];

  /** RV-T4C-06: does this app mount the tab strip (the viewing room) or list its Views and Queries elsewhere (the Cleanroom)? */
  const hasTabs = tabs !== undefined && tabs !== null;

  return (
    <div className="compose-editor-container editor-container" style={{ flex: editorFlex }} data-testid="compose-editor">
      {unavailable ? (
        <div className="compose-unavailable" role="alert" data-testid="compose-unavailable">
          This build cannot show Views and Queries: {unavailable}. They are shown read-only — never an empty table.
        </div>
      ) : null}
      {!doc ? (
        <div className="compose-editor-container editor-container compose-unparsable" role="alert" data-testid="compose-unparsable">
          There are no Views or Queries here yet.
        </div>
      ) : null}
      {tabs}
      {activeNode ? (
        <div className="compose-toolbar compose-view-bar" data-testid="compose-view-bar">
          <label>
            Table name{" "}
            <input
              value={pendingLabel(activeIndex) ?? String(activeNode.label)}
              onChange={(e) => onLabelInput(activeIndex, e.target.value)}
              aria-label="Table name the SQL references"
              aria-invalid={labelProblemNow !== null}
              aria-describedby={labelProblemNow ? "vr-compose-label-problem" : undefined}
              data-testid="compose-view-label"
              spellCheck={false}
              disabled={disabled}
            />
          </label>
          {labelProblemNow ? (
            <span className="compose-label-problem" id="vr-compose-label-problem" role="alert" data-testid="compose-label-problem">
              {labelProblemNow}
            </span>
          ) : null}
          {nodeBarExtra && activeNode ? nodeBarExtra(activeNode) : null}
          {activeQuery ? (
            <>
              <span className="compose-mode" role="group" aria-label="Edit as">
                <button
                  type="button"
                  className="compose-mode-button"
                  aria-pressed={!draftOf(activeIndex).json}
                  onClick={() => {
                    // The JSON editor unmounts with its view: its hook goes with it. A VALID draft is
                    // already the document's (it committed as I typed) and is dropped with the view, so
                    // the JSON I see next is the node's — SQL edits included. An invalid one stays (R16).
                    if (draftOf(activeIndex).error === undefined) dropDraft(activeIndex);
                    delete byLabel.current[`${nodes[activeIndex]?.label}:json`];
                    writeDraft(activeIndex, { json: false });
                  }}
                  data-testid="compose-mode-sql"
                >
                  SQL
                </button>
                <button
                  type="button"
                  className="compose-mode-button"
                  aria-pressed={!!draftOf(activeIndex).json}
                  onClick={() => {
                    // The JSON view opens on the node's definition — or on the JSON I was still
                    // writing: a draft (valid or not) is never thrown away by the switch (R16).
                    writeDraft(activeIndex, { json: true });
                  }}
                  data-testid="compose-mode-json"
                >
                  JSON
                </button>
              </span>
              <button
                type="button"
                className="compose-depends"
                ref={dependsButton}
                aria-haspopup="listbox"
                aria-expanded={dependsOpen}
                onClick={() => setDependsOpen((open) => !open)}
                data-testid="compose-depends"
                disabled={disabled}
              >
                Depends on ▾
              </button>
              {/* The selected dependencies, DERIVED from the node's `dependsOn` (the one source of truth): a CHIP
                  per dependency showing its LABEL (R25: no kind in the text, no kind-coloured fill, no
                  kind-coloured edge — the kind lives in the chip's accessible name and its tooltip),
                  each with its own remove control. They wrap; the row never scrolls (R22). */}
              <span className="compose-dep-badges" role="group" aria-label={`Depends on: ${activeQuery.dependsOn.map((l) => `${badgeKind(l, nodes)} ${l}`).join(", ") || "nothing"}`} data-testid="compose-dep-badges">
                {activeQuery.dependsOn.length === 0 ? <span className="compose-dep-none">nothing yet</span> : null}
                {activeQuery.dependsOn.map((label, at) => {
                  const kind = badgeKind(label, nodes);
                  const name = `${kind} ${label}`;
                  return (
                    <span
                      key={label}
                      className="compose-dep-badge"
                      role="group"
                      aria-label={name}
                      title={name}
                      data-name={name}
                      data-kind={kind === "Gone" ? "missing" : kind.toLowerCase()}
                      data-testid="compose-dep-badge"
                    >
                      <span className="compose-dep-badge-label">{label}</span>
                      <button
                        type="button"
                        className="compose-dep-badge-remove"
                        aria-label={`Remove dependency ${name}`}
                        title={`Remove the dependency on ${name}`}
                        disabled={disabled}
                        data-testid="compose-dep-badge-remove"
                        ref={(el) => {
                          badgeRemoveButtons.current[at] = el;
                        }}
                        onClick={() => setDependsOn(activeIndex, label, false, at)}
                      >
                        ×
                      </button>
                    </span>
                  );
                })}
              </span>
              {dependsOpen
                ? createPortal(
                    <div
                      className="compose-depends-menu"
                      role="listbox"
                      aria-multiselectable="true"
                      aria-label="Depends on"
                      data-testid="compose-depends-menu"
                      ref={dependsMenu.ref}
                      style={dependsMenu.style}
                      onKeyDown={(e) => dependsMenu.onKeyDown(e)}
                    >
                      {others.length > 6 ? (
                        <input
                          className="compose-depends-search"
                          type="search"
                          placeholder="Find a View or Query…"
                          aria-label="Find a View or a Query"
                          value={dependsSearch}
                          onChange={(e) => {
                            setDependsSearch(e.target.value);
                            setDependsExpanded(false);
                          }}
                          data-testid="compose-depends-search"
                        />
                      ) : null}
                      {others.length === 0 ? <div className="compose-depends-none">nothing else yet — add a View or a Query with +</div> : null}
                      {others.length > 0 && candidates.length === 0 ? <div className="compose-depends-none">nothing matches</div> : null}
                      {missing.map((label) => (
                        <button
                          key={label}
                          type="button"
                          role="option"
                          className="compose-depends-item compose-depends-missing"
                          aria-selected="true"
                          data-kind="missing"
                          data-testid={`compose-depends-on-${label}`}
                          onClick={() => setDependsOn(activeIndex, label, false)}
                        >
                          <span className="compose-tab-kind compose-tab-kind-missing">Gone</span> {label} ✓
                        </button>
                      ))}
                      {visibleOthers.map((other) => {
                        const kind = kindOf(other);
                        const selected = activeQuery.dependsOn.includes(String(other.label));
                        return (
                          <button
                            key={String(other.label)}
                            type="button"
                            role="option"
                            className="compose-depends-item"
                            aria-selected={selected}
                            data-kind={kind}
                            data-testid={`compose-depends-on-${String(other.label)}`}
                            ref={other === visibleOthers[0] ? dependsMenu.firstItem : undefined}
                            onClick={() => setDependsOn(activeIndex, String(other.label), !selected)}
                          >
                            <span className={`compose-tab-kind compose-tab-kind-${kind}`}>{BADGE[kind]}</span> {String(other.label)}
                            {selected ? " ✓" : ""}
                          </button>
                        );
                      })}
                      {pickerWindow.hiddenCount > 0 ? (
                        <button
                          type="button"
                          role="option"
                          className="compose-depends-item compose-depends-more"
                          aria-label={moreLabel(pickerWindow.hiddenCount)}
                          data-testid="compose-depends-more"
                          onClick={() => setDependsExpanded(true)}
                        >
                          {moreLabel(pickerWindow.hiddenCount)}
                        </button>
                      ) : null}
                    </div>,
                    getPortalHost(),
                  )
                : null}
            </>
          ) : (
            <span className="compose-resource-type">{String(isViewNode(activeNode) ? activeNode.viewDefinition.resource : "")}</span>
          )}
          <button className="compose-remove" onClick={() => removeNode(activeIndex)} data-testid="compose-remove-view" disabled={disabled}>
            Remove
          </button>
          <button className="compose-export" onClick={exportNode} data-testid="compose-export" title={`Export ${String(activeNode.label)} as a FHIR Bundle: its Library (a Query), the Queries it depends on, their Views`}>
            Export {String(activeNode.label)}
          </button>
        </div>
      ) : null}
      {/* RV-T4C-06: a TAB PANEL only when this app mounts the tab strip that owns it
          (the viewing room). The Cleanroom lists its Views and Queries in its drawer, so
          there is no tab for this panel to belong to — it is a labelled region, not a
          panel pointing at an id that does not exist. */}
      <div
        id="compose-panel"
        className="compose-editor-host"
        {...(hasTabs
          ? { role: "tabpanel", "aria-labelledby": activeIndex >= 0 ? `compose-tab-${activeIndex}` : undefined }
          : { role: "group", "aria-label": "The View or Query you picked" })}
      >
        {nodes.length === 0 ? (
          <div className="compose-empty" data-testid="compose-empty">
            Add a View or a Query
          </div>
        ) : null}
        {nodes.map((node, i) => (
          <div key={String(node.label)} hidden={i !== activeIndex} className="compose-editor-pane" data-testid={`compose-pane-${String(node.label)}`}>
            {/* Exactly ONE editor per pane (R13): the SQL editor or its JSON view, never both. */}
            {isQueryNode(node) && draftOf(i).json ? (
              <div className="compose-json-pane">
                {/* Mounts on demand each time the JSON view opens (no path, no kept model): its text is the
                    node's definition, or the draft I left. The box is `.compose-json-pane`: full size of the
                    pane (styles.css) — Monaco lays itself out absolutely inside it (R16). */}
                <Editor
                  key={draftOf(i).mount ?? 0}
                  language="json"
                  defaultValue={draftOf(i).text ?? nodeTabJson(node, doc!)}
                  onChange={(next) => setNodeJson(i, next ?? "")}
                  onMount={(editor) => expose(i, String(node.label), "json", editor)}
                  theme="vs-dark"
                  options={monacoOptions}
                />
              </div>
            ) : (
              <Editor
                language={isQueryNode(node) ? "sql" : "json"}
                value={isQueryNode(node) ? node.sql : (draftOf(i).text ?? nodeTabJson(node, doc!))}
                onChange={(next) => (isQueryNode(node) ? setNodeSql(i, next) : setNodeJson(i, next ?? ""))}
                onMount={(editor) => expose(i, String(node.label), "sql", editor)}
                // Monaco keeps one model per path: a node's model follows its LABEL (stable under
                // removals, new after a rename), and every model dies with this editor (below).
                path={`compose-node-${String(node.label)}`}
                theme="vs-dark"
                options={monacoOptions}
              />
            )}
            {isQueryNode(node) && draftOf(i).json ? (
              <div className="compose-json-hint" data-testid="compose-json-hint">
                This is the Query&apos;s Library: its SQL is base64 in <code>content[0].data</code>; each <code>depends-on</code> entry names a View or a Query of this workspace by
                its table name. Edits to <code>id</code>, <code>url</code>, <code>title</code>, <code>description</code> and <code>status</code> are not kept.
              </div>
            ) : null}
            {draftOf(i).error ? (
              <div className="compose-json-error" role="alert" data-testid="compose-json-error">
                {draftOf(i).error}
                <button type="button" className="compose-json-discard" onClick={() => {
                  // An explicit discard is the one other way a draft goes (Amendment 6 draft rule).
                  dropDraft(i);
                  writeDraft(i, { mount: (draftOf(i).mount ?? 0) + 1 });
                }} data-testid="compose-json-discard">
                  Discard this edit
                </button>
              </div>
            ) : null}
          </div>
        ))}
      </div>
    </div>
  );
});

const monacoOptions = {
  minimap: { enabled: false },
  fontSize: 12,
  wordWrap: "on" as const,
  scrollBeyondLastLine: false,
  automaticLayout: true,
};
