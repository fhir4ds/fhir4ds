/**
 * ComposeEditor: the canvas — ONE surface for every composition (plan §6.9,
 * Amendment 4 "one canvas").
 *
 * A composition is a flat list of nodes; every node is a View or a Query
 * and nothing else. One tab per node, badged with its kind in text and in
 * its accessible name (`View patients`, `Query adults`). Any node runs when
 * its tab is active; there is no primary and no Run button (Amendment 3):
 * the app re-runs when the tab changes or the text is edited, and reports
 * the run in the results footer. Nothing mechanical lives here — no run
 * line, no steps, no counters; they are in the SQL tab ("How this ran").
 *
 * Every node's bar: its label (the table name the SQL references — a
 * sql-name, or an inline invalid state that blocks the commit), and for a
 * Query its dependencies as BADGES (`<Kind> <label>`, each with its own
 * remove control — R22), a "Depends on" multi-select that writes the same
 * `dependsOn`, and a SQL | JSON switch: the SQL editor holds its body; the
 * JSON editor holds the REAL Library (R19, `web/shared/compose/queryLibrary.ts`):
 * the SQL base64 in `content.data`, one `depends-on` entry per dependency,
 * and an edit decodes back into the node. ONE "+" offers Add View… / Add
 * Query… / Add Query from Library… (a new Query opened on its JSON view).
 * Both menus render through a portal to the app's portal host with
 * `position: fixed`, so no scroll container or the composer's own Monaco
 * containment can clip them. Export gives the Bundle of the ACTIVE node.
 *
 * Every edit is committed by re-serialising the WHOLE document through
 * `onChange`, so the app's one source of truth, its dirty guard and its
 * auto-recalculation all keep working unchanged. The picker and a Query's
 * JSON tab are one field: both write `dependsOn` through the same commit.
 *
 * Editing is LENIENT: a label that is mid-word, or a node whose JSON is not
 * valid yet, stays editable. Validation happens when the composition runs
 * (in the worker), where problems are reported as diagnostics.
 */

import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent, type RefObject } from "react";
import { createPortal } from "react-dom";
import Editor from "@monaco-editor/react";
import {
  composeBundleFileName,
  composeLabelProblem,
  composeNodeBundle,
  isQueryNode,
  isViewNode,
  migrateComposeDocument,
  newComposeQuery,
  newComposeView,
  resourceForLabel,
  serializeComposeDocument,
  type ComposeDocument,
  type ComposeNode,
} from "../lib/compose";
import type { NodeKind } from "../../../shared/compose/composeStatus";
import type { NodeTarget } from "../lib/protocol";
import { getPortalHost } from "../../../shared/compose/portalHost";
import { focusedElementOf } from "../../../shared/compose/focusedElement";
import { moreLabel, windowPicker } from "../../../shared/compose/pickerWindow";
import { applyQueryLibrary, badgeFocusTarget, decodeQueryLibrary, queryLibraryJson } from "../../../shared/compose/queryLibrary";

interface Props {
  /** The full composition document as text (the app's source of truth). */
  text: string;
  onChange: (nextText: string) => void;
  /** The active tab changed: this is the node the next run targets. */
  onTargetChange: (target: NodeTarget) => void;
  /** Why composition is unavailable on this build, when it is (the composer is disabled and says so). */
  unavailable: string | null;
  /** How much of the Composition pane the code takes (`flex` shorthand, a share its boundary with the output sets — R14). */
  editorFlex: string;
}

/** The document as far as its SHAPE goes, ignoring validation problems; a persisted v2 document is read through the migration. */
export function parseComposeLeniently(text: string): ComposeDocument | null {
  try {
    return migrateComposeDocument(JSON.parse(text));
  } catch {
    return null;
  }
}

/** The JSON a node's editor tab shows: a View is its plain ViewDefinition; a Query is its `sql-query` Library (R19). */
export function nodeTabJson(node: ComposeNode, doc: ComposeDocument): string {
  return isQueryNode(node) ? queryLibraryJson(node, doc) : JSON.stringify(node.viewDefinition, null, 2);
}

const kindOf = (node: ComposeNode): NodeKind => (isQueryNode(node) ? "query" : "view");
const BADGE: Record<NodeKind, string> = { view: "View", query: "Query" };
const isJsonObject = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);

/** A dependency badge's kind word: the node's kind, or `Gone` for a label that names no node any more (it can still be removed). */
function badgeKind(label: string, nodes: ReadonlyArray<ComposeNode>): string {
  const node = nodes.find((n) => n.label === label);
  return node ? BADGE[kindOf(node)] : "Gone";
}

/** The label's problem for THIS document: the sql-name rule, and no two nodes under one label (two editors would write one table). */
function labelProblem(label: string, nodes: ReadonlyArray<ComposeNode>, index: number): string | null {
  const own = composeLabelProblem(label);
  if (own) return own;
  return nodes.some((other, j) => j !== index && other.label === label)
    ? `Another node is already called "${label}" — each node needs its own label (it is a table name).`
    : null;
}

/** What this component needs of a Monaco editor instance (the hooks, the model). */
interface MonacoLike {
  getModel(): { dispose(): void } | null;
  getValue(): string;
  setValue(next: string): void;
}

export function ComposeEditor({ text, onChange, onTargetChange, unavailable, editorFlex }: Props) {
  const doc = useMemo(() => parseComposeLeniently(text), [text]);
  const nodes = doc?.nodes ?? [];
  /** The open tab, by label. `null` opens the LAST node — a migrated composition's former SQLQuery, a lifted sample's one View. */
  const [activeLabel, setActive] = useState<string | null>(null);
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

  /** Per-node JSON as the user typed it; cleared when the node list changes. */
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [jsonErrors, setJsonErrors] = useState<Record<number, string>>({});
  /** A label that is not a sql-name (or is taken) stays here, uncommitted, until it is fixed. */
  const [labelDrafts, setLabelDrafts] = useState<Record<number, string>>({});
  /** Query nodes whose tab shows the JSON editor rather than the SQL one. */
  const [jsonMode, setJsonMode] = useState<Record<number, boolean>>({});
  /** Bumped to re-mount a node's JSON editor (uncontrolled) when the picker or a badge wrote `dependsOn` under it (RV-A6-05). */
  const [jsonMount, setJsonMount] = useState<Record<number, number>>({});
  /** The badge remove control that takes focus after a removal (R22): `[index, position]`, or `[index, null]` for the picker trigger. */
  const pendingBadgeFocus = useRef<[number, number | null] | null>(null);
  const badgeRemoveButtons = useRef<Array<HTMLButtonElement | null>>([]);
  const editors = useRef<Record<string, unknown>>({});
  const addButton = useRef<HTMLButtonElement | null>(null);

  const commit = (mutate: (d: ComposeDocument) => void, resetsDrafts = false) => {
    const current = parseComposeLeniently(text);
    if (!current) return;
    mutate(current);
    if (resetsDrafts) {
      setDrafts({});
      setJsonErrors({});
      setLabelDrafts({});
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

  const expose = (key: string, editor: unknown) => {
    editors.current[key] = editor;
    (window as any).__vrComposeEditors = editors.current;
  };

  // The app-wide editor hook (tests, focus handling) is the ACTIVE editor;
  // the document hook replaces the whole composition the way an edit would.
  useEffect(() => {
    (window as any).__vrComposeEditors = editors.current;
    (window as any).__vrVdEditor =
      activeIndex >= 0 ? editors.current[jsonMode[activeIndex] ? `node:${activeIndex}:json` : `node:${activeIndex}`] : undefined;
    (window as any).__vrComposeSetDocument = (next: string) => onChange(next);
    (window as any).__vrComposeDocument = () => text;
  });

  const dropDraft = (index: number) => {
    setDrafts((prev) => {
      const rest = { ...prev };
      delete rest[index];
      return rest;
    });
    setJsonErrors((prev) => {
      const rest = { ...prev };
      delete rest[index];
      return rest;
    });
  };

  const setNodeJson = (index: number, next: string) => {
    if (next === undefined) return;
    setDrafts((prev) => ({ ...prev, [index]: next }));
    let parsed: unknown;
    try {
      parsed = JSON.parse(next);
    } catch (e) {
      setJsonErrors((prev) => ({ ...prev, [index]: `Not valid JSON yet: ${(e as Error).message}` }));
      return;
    }
    if (!isJsonObject(parsed)) {
      setJsonErrors((prev) => ({ ...prev, [index]: "Not a Library yet: a node definition is a JSON object." }));
      return;
    }
    if (doc) {
      const node = doc.nodes[index];
      if (node && isQueryNode(node)) {
        // A Query's JSON is its Library (R19): decode it, or say why it cannot be — the draft stays either way.
        const decoded = decodeQueryLibrary(parsed, doc, node.label);
        if (!decoded.ok) {
          setJsonErrors((prev) => ({ ...prev, [index]: `Not a Library this composer can read: ${decoded.problem}` }));
          return;
        }
      }
    }
    setJsonErrors((prev) => {
      const rest = { ...prev };
      delete rest[index];
      return rest;
    });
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
      const before = node.label;
      node.label = label;
      node.resource = resourceForLabel(node, label);
      // A dependency names a node by its label: every node that depends on this one follows the rename.
      for (const other of d.nodes) if (isQueryNode(other)) other.dependsOn = other.dependsOn.map((l) => (l === before ? label : l));
    });
    // The open tab follows the node it was on, under its new name.
    if (index === activeIndex) setActive(label);
  };

  const onLabelInput = (index: number, label: string) => {
    const problem = labelProblem(label, nodes, index);
    if (problem) {
      setLabelDrafts((prev) => ({ ...prev, [index]: label }));
      return;
    }
    setLabelDrafts((prev) => {
      if (!(index in prev)) return prev;
      const rest = { ...prev };
      delete rest[index];
      return rest;
    });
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
    if (!(index in jsonErrors)) dropDraft(index);
    setJsonMount((m) => ({ ...m, [index]: (m[index] ?? 0) + 1 }));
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

  // Choosing from the "+" menu adds the node, opens its tab (the app then
  // runs it) and closes the menu.
  const addNode = (make: (existing: ReadonlyArray<ComposeNode>) => ComposeNode, onJsonView = false) => {
    const node = make(nodes);
    const index = nodes.length;
    commit((d) => {
      d.nodes.push(node);
    }, true);
    setAddOpen(false);
    addButton.current?.focus();
    setActive(node.label);
    // "Add Query from Library…" opens the new Query on its JSON view: a Library pasted there becomes the Query.
    if (onJsonView) setJsonMode((m) => ({ ...m, [index]: true }));
  };

  const onAddKeyDown = (e: ReactKeyboardEvent) => {
    if (e.key === "Enter" || e.key === " " || e.key === "ArrowDown") {
      e.preventDefault();
      setAddOpen(true);
    }
  };

  const [addOpen, setAddOpen] = useState(false);
  const addMenu = useAnchoredMenu(addOpen, addButton, "compose-add-menu", () => setAddOpen(false));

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
  const labelProblemNow = activeNode ? labelProblem(activeIndex in labelDrafts ? labelDrafts[activeIndex] : activeNode.label, nodes, activeIndex) : null;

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

  return (
    <div className="editor-container" style={{ flex: editorFlex }} data-testid="compose-editor">
      {unavailable ? (
        <div className="compose-unavailable" role="alert" data-testid="compose-unavailable">
          This build cannot compose: {unavailable}. The composition is shown read-only — it never shows an empty table.
        </div>
      ) : null}
      {!doc ? (
        <div className="editor-container compose-unparsable" role="alert" data-testid="compose-unparsable">
          The composition is not a document with nodes yet.
        </div>
      ) : null}
      <div className="compose-toolbar">
        <div className="tab-strip" role="tablist" aria-label="Composition nodes" data-testid="compose-tabs">
          {nodes.map((node, i) => {
            const kind = kindOf(node);
            const label = String(node.label);
            const isActive = i === activeIndex;
            return (
              <button
                key={label}
                id={`vr-compose-tab-${i}`}
                role="tab"
                aria-controls="vr-compose-panel"
                aria-selected={isActive}
                aria-label={`${BADGE[kind]} ${label}`}
                className={`compose-tab-kind-${kind}${isActive ? " active" : ""}`}
                onClick={() => setActive(label)}
                data-testid={`compose-tab-${label}`}
                data-kind={kind}
                title={isViewNode(node) ? `View — ${String(node.viewDefinition.resource)}` : `Query — depends on ${node.dependsOn.join(", ") || "nothing"}`}
              >
                <span className="compose-tab-kind">{BADGE[kind]}</span> {label}
              </button>
            );
          })}
          <span className="compose-add-root" data-testid="compose-add-root">
            <button
              type="button"
              className="compose-add"
              ref={addButton}
              aria-haspopup="menu"
              aria-expanded={addOpen}
              aria-label="Add a View or a Query"
              onClick={() => setAddOpen((open) => !open)}
              onKeyDown={onAddKeyDown}
              data-testid="compose-add"
              title="Add a View or a Query to the composition"
              disabled={disabled}
            >
              +
            </button>
          </span>
        </div>
      </div>
      {addOpen
        ? createPortal(
            <div
              className="compose-add-menu"
              role="menu"
              aria-label="Add a View or a Query"
              data-testid="compose-add-menu"
              ref={addMenu.ref}
              style={addMenu.style}
              onKeyDown={(e) => addMenu.onKeyDown(e)}
            >
              <button type="button" role="menuitem" className="compose-add-item" onClick={() => addNode(newComposeView)} data-testid="compose-add-view" ref={addMenu.firstItem}>
                Add View…
              </button>
              <button type="button" role="menuitem" className="compose-add-item" onClick={() => addNode(newComposeQuery)} data-testid="compose-add-query">
                Add Query…
                <span className="compose-add-hint">over the Views and Queries it depends on</span>
              </button>
              <button type="button" role="menuitem" className="compose-add-item" onClick={() => addNode(newComposeQuery, true)} data-testid="compose-add-query-from-library">
                Add Query from Library…
                <span className="compose-add-hint">a new Query, opened on its JSON — paste the Library there</span>
              </button>
            </div>,
            getPortalHost(),
          )
        : null}
      {activeNode ? (
        <div className="compose-toolbar compose-view-bar" data-testid="compose-view-bar">
          <label>
            Table name{" "}
            <input
              value={activeIndex in labelDrafts ? labelDrafts[activeIndex] : String(activeNode.label)}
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
          {activeQuery ? (
            <>
              <span className="compose-mode" role="group" aria-label="Edit as">
                <button
                  type="button"
                  className="compose-mode-button"
                  aria-pressed={!jsonMode[activeIndex]}
                  onClick={() => {
                    // The JSON editor unmounts with its view: its hook goes with it. A VALID draft is
                    // already the document's (it committed as I typed) and is dropped with the view, so
                    // the JSON I see next is the node's — SQL edits included. An invalid one stays (R16).
                    if (!(activeIndex in jsonErrors)) dropDraft(activeIndex);
                    delete editors.current[`node:${activeIndex}:json`];
                    setJsonMode((m) => ({ ...m, [activeIndex]: false }));
                  }}
                  data-testid="compose-mode-sql"
                >
                  SQL
                </button>
                <button
                  type="button"
                  className="compose-mode-button"
                  aria-pressed={!!jsonMode[activeIndex]}
                  onClick={() => {
                    // The JSON view opens on the node's definition — or on the JSON I was still
                    // writing: a draft (valid or not) is never thrown away by the switch (R16).
                    setJsonMode((m) => ({ ...m, [activeIndex]: true }));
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
              {/* The selected dependencies, DERIVED from the node's `dependsOn` (the one source of truth): a badge
                  per dependency, `<Kind> <label>` in text (the colour is a second signal only), each with its own
                  remove control. They wrap; the row never scrolls (R22). */}
              <span className="compose-dep-badges" role="group" aria-label={`Depends on: ${activeQuery.dependsOn.map((l) => `${badgeKind(l, nodes)} ${l}`).join(", ") || "nothing"}`} data-testid="compose-dep-badges">
                {activeQuery.dependsOn.length === 0 ? <span className="compose-dep-none">nothing yet</span> : null}
                {activeQuery.dependsOn.map((label, at) => {
                  const kind = badgeKind(label, nodes);
                  const name = `${kind} ${label}`;
                  return (
                    <span key={label} className="compose-dep-badge" data-kind={kind === "Gone" ? "missing" : kind.toLowerCase()} data-testid="compose-dep-badge">
                      <span className={`compose-tab-kind compose-tab-kind-${kind === "Gone" ? "missing" : kind.toLowerCase()}`}>{kind}</span> {label}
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
                          placeholder="Find a node…"
                          aria-label="Find a node"
                          value={dependsSearch}
                          onChange={(e) => {
                            setDependsSearch(e.target.value);
                            setDependsExpanded(false);
                          }}
                          data-testid="compose-depends-search"
                        />
                      ) : null}
                      {others.length === 0 ? <div className="compose-depends-none">no other node yet — add one with +</div> : null}
                      {others.length > 0 && candidates.length === 0 ? <div className="compose-depends-none">no node matches</div> : null}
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
      <div id="vr-compose-panel" role="tabpanel" aria-labelledby={activeIndex >= 0 ? `vr-compose-tab-${activeIndex}` : undefined} className="compose-editor-host">
        {nodes.length === 0 ? (
          <div className="compose-empty" data-testid="compose-empty">
            Add a View or a Query
          </div>
        ) : null}
        {nodes.map((node, i) => (
          <div key={String(node.label)} hidden={i !== activeIndex} className="compose-editor-pane" data-testid={`compose-pane-${String(node.label)}`}>
            {/* Exactly ONE editor per pane (R13): the SQL editor or its JSON view, never both. */}
            {isQueryNode(node) && jsonMode[i] ? (
              <div className="compose-json-pane">
                {/* Mounts on demand each time the JSON view opens (no path, no kept model): its text is the
                    node's definition, or the draft I left. The box is `.compose-json-pane`: full size of the
                    pane (styles.css) — Monaco lays itself out absolutely inside it (R16). */}
                <Editor
                  key={jsonMount[i] ?? 0}
                  language="json"
                  defaultValue={drafts[i] ?? nodeTabJson(node, doc!)}
                  onChange={(next) => setNodeJson(i, next ?? "")}
                  onMount={(editor) => expose(`node:${i}:json`, editor)}
                  theme="vs-dark"
                  options={monacoOptions}
                />
              </div>
            ) : (
              <Editor
                language={isQueryNode(node) ? "sql" : "json"}
                value={isQueryNode(node) ? node.sql : (drafts[i] ?? nodeTabJson(node, doc!))}
                onChange={(next) => (isQueryNode(node) ? setNodeSql(i, next) : setNodeJson(i, next ?? ""))}
                onMount={(editor) => expose(`node:${i}`, editor)}
                // Monaco keeps one model per path: a node's model follows its LABEL (stable under
                // removals, new after a rename), and every model dies with this editor (below).
                path={`compose-node-${String(node.label)}`}
                theme="vs-dark"
                options={monacoOptions}
              />
            )}
            {isQueryNode(node) && jsonMode[i] ? (
              <div className="compose-json-hint" data-testid="compose-json-hint">
                This is the Query&apos;s Library: its SQL is base64 in <code>content[0].data</code>; each <code>depends-on</code> entry names a View or a Query of this composition by
                its table name. Edits to <code>id</code>, <code>url</code>, <code>title</code>, <code>description</code> and <code>status</code> are not kept.
              </div>
            ) : null}
            {jsonErrors[i] ? (
              <div className="compose-json-error" role="alert" data-testid="compose-json-error">
                {jsonErrors[i]}
                <button type="button" className="compose-json-discard" onClick={() => {
                  // An explicit discard is the one other way a draft goes (Amendment 6 draft rule).
                  dropDraft(i);
                  setJsonMount((m) => ({ ...m, [i]: (m[i] ?? 0) + 1 }));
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
}

/**
 * A menu that renders through a portal and floats `position: fixed` beside
 * its anchor button (below, right-aligned; flipped above when there is no
 * room below). Nothing in the DOM clips it. It closes on Escape, on Tab, on
 * a pointer press outside, and when a scroll takes its anchor out of view;
 * any other scroll or resize re-places it. The
 * arrow keys move between its items; Enter/Space activate the focused one.
 */
function useAnchoredMenu(
  open: boolean,
  anchor: RefObject<HTMLElement | null>,
  testId: string,
  close: () => void,
): { ref: RefObject<HTMLDivElement | null>; style: CSSProperties; firstItem: RefObject<HTMLButtonElement | null>; onKeyDown: (e: ReactKeyboardEvent<HTMLDivElement>) => void } {
  const ref = useRef<HTMLDivElement | null>(null);
  const firstItem = useRef<HTMLButtonElement | null>(null);
  // The focused element WHERE the menu lives (a shadow root's `document.activeElement` is the HOST).
  const focusedIn = focusedElementOf;
  // Off-stage and hidden until placed (a layout effect, before first paint), so nothing ever flashes.
  const [style, setStyle] = useState<CSSProperties>({ position: "fixed", left: -10_000, top: -10_000, visibility: "hidden" });

  const place = () => {
    const button = anchor.current;
    const menu = ref.current;
    if (!button || !menu) return;
    const r = button.getBoundingClientRect();
    // The anchor scrolled out of view: there is nothing left to hang the menu from.
    if (r.bottom < 0 || r.top > window.innerHeight || r.right < 0 || r.left > window.innerWidth) {
      close();
      return;
    }
    const firstTime = menu.style.visibility !== "visible";
    const w = menu.offsetWidth;
    const h = menu.offsetHeight;
    const left = Math.max(4, Math.min(r.right - w, window.innerWidth - 4 - w));
    const below = r.bottom + 4;
    const top = below + h <= window.innerHeight - 4 ? below : Math.max(4, r.top - 4 - h);
    // Shown by the DOM write (immediate), and by React's (the source of truth for the next render).
    menu.style.visibility = "visible";
    setStyle({ position: "fixed", left, top, visibility: "visible" });
    // Focus lands on the first item the moment the menu is on stage.
    if (firstTime) firstItem.current?.focus({ preventScroll: true });
  };

  useLayoutEffect(() => {
    if (!open) return;
    place();
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps
  // Every opening starts off-stage and hidden, so the first item is focused exactly once per opening.
  useEffect(() => {
    if (!open) setStyle({ position: "fixed", left: -10_000, top: -10_000, visibility: "hidden" });
  }, [open]);

  // The menu's keys, as a plain function: React's onKeyDown and the document listener below both call it.
  const onKey = (e: { key: string; preventDefault(): void }) => {
    const items = Array.from(ref.current?.querySelectorAll<HTMLElement>('[role="menuitem"], [role="option"]') ?? []);
    const at = items.findIndex((el) => el === focusedIn(ref.current));
    if (e.key === "Escape") {
      e.preventDefault();
      close();
      anchor.current?.focus();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Home" || e.key === "End") {
      e.preventDefault();
      const step = e.key === "ArrowDown" || e.key === "End" ? 1 : -1;
      const next = e.key === "Home" ? items[0] : e.key === "End" ? items.at(-1) : items[(at + step + items.length) % items.length];
      next?.focus();
    } else if (e.key === "Tab") {
      close();
    }
  };

  useEffect(() => {
    if (!open) return;
    const onPointer = (e: PointerEvent) => {
      const target = e.target instanceof Node ? e.target : null;
      const inside = (el: Element | null) => !!el?.closest(`[data-testid="${testId}"]`);
      if (inside(target as Element | null) || (target && anchor.current?.contains(target))) return;
      close();
    };
    // Any scroll (the page, a pane, an editor) can move the anchor: follow it; close only when it left the viewport.
    const onScroll = () => place();
    // On the document, capturing: an app's own Escape/arrow handlers cannot swallow the menu's keys.
    const onDocKey = (e: KeyboardEvent) => {
      // Only while focus is in the menu (or on its anchor, for Escape); any other key target is left alone.
      const inMenu = ref.current !== null && ref.current.contains(focusedIn(ref.current));
      const onAnchor = anchor.current !== null && focusedIn(anchor.current) === anchor.current;
      if (!inMenu && !(onAnchor && e.key === "Escape")) return;
      onKey(e);
      // Handled here once: React's onKeyDown must not handle it a second time.
      e.stopPropagation();
    };
    document.addEventListener("keydown", onDocKey, true);
    window.addEventListener("pointerdown", onPointer);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", place);
    return () => {
      document.removeEventListener("keydown", onDocKey, true);
      window.removeEventListener("pointerdown", onPointer);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", place);
    };
  }, [open, testId]); // eslint-disable-line react-hooks/exhaustive-deps

  const onKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => onKey(e);
  return { ref, style, firstItem, onKeyDown };
}

const monacoOptions = {
  minimap: { enabled: false },
  fontSize: 12,
  wordWrap: "on" as const,
  scrollBeyondLastLine: false,
  automaticLayout: true,
};
