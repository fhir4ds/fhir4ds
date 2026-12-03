/**
 * SqlQueryPane — the composition canvas in the CQL Cleanroom (Amendment 4,
 * "one canvas"; a port of the viewing room's `ComposeEditor` + footer).
 *
 * A composition is stored in the Views drawer (`kind: "sqlquery"`); it is a
 * flat list of nodes, every one a View or a Query and nothing else — the
 * pane never says SQLQuery / SQLView / ViewDefinition (the exported files'
 * words). The active tab is the node that runs, by itself: a tab change, an
 * edit, a new set of MeasureReports — no Run button. The run's status is one
 * quiet line in the results footer (`compose-status`). There is NO
 * Diagnostics tab and no composition header (Amendment 6, R17 — the viewing
 * room's canvas): every error and warning of the last run is the notice block
 * ABOVE the table (`sqlquery-diagnostics`, with its severity); the three
 * steps and the counters are detail under the SQL tab ("How this ran"). The
 * boundary between the code and the results is resizable (R14: drag, or the
 * arrow keys on it; not persisted); the tab strip wraps (R15); the picker
 * lists a few nodes and a "+N more" row (R15).
 *
 * DOCTRINE (web/cql-cleanroom/AGENTS.md, ViewPane.tsx): Views-drawer
 * ViewDefinitions run over MeasureReports ONLY — unchanged. A composition is
 * a SEPARATE kind in the same drawer: every View STATES its source
 * (`dataset` | `measureReports`) and says so on its tab and in its bar.
 *
 * MeasureReports (feature plan §5.3): a composition that reads them FAILS
 * when the measure has not been evaluated ("no MeasureReports in this
 * session") — an empty table is never staged as success. When the CQL or the
 * dataset changed since the evaluation, the run succeeds and a banner says
 * the reports are older than the CQL.
 *
 * The document (`entry.resource`) is the single source of truth; edits
 * persist through `onChange` (a persisted `compose: 1` document is read
 * through the migration, written back only when the user edits).
 *
 * R24 (0.0.28): the pane has NO tab strip, no "+" menu, no rename input and
 * no Remove button — the composition's nodes are rows of the Views drawer
 * (LEFT pane), which adds, renames and removes them; this pane shows the
 * composition's ACTIVE node (`entry.activeNode`) and its run. It is replaced
 * by the shared node surface (`@fhir4ds/compose-ui`) in the same release;
 * nothing here is polished further.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  composeBundleFileName,
  composeNodeBundle,
  isQueryNode,
  isViewNode,
  migrateComposeDocument,
  serializeComposeDocument,
  type ComposeDocument,
  type ComposeNode,
  type ComposeSource,
} from "../../../shared/compose/composeDocument";
import { applyQueryLibrary, decodeQueryLibrary, isLibraryResource } from "../../../shared/compose/queryLibrary";
import { getPortalHost } from "../../../shared/compose/portalHost";
import { composeTargetOfNode, type NodeTarget } from "../../../shared/compose/composeSteps";
import { HOW_IT_RAN_TITLE, howItRan, thrownRun, type ViewKinds } from "../../../shared/compose/composeReport";
import { moreLabel, windowPicker } from "../../../shared/compose/pickerWindow";
import { statusLine, type NodeKind, type NodeRef, type RowsFrom, type RunStatus } from "../../../shared/compose/composeStatus";
import { runComposerNode } from "../lib/composeRun";
import { composeActiveLabel } from "../lib/navSections";
import { workerRequest } from "./BootOverlay";
import { Splitter } from "./Splitter";
import { useAnchoredMenu } from "./useAnchoredMenu";
import type { ComposeSqlQueryResult, ReportsProvenance } from "../lib/protocol";

export interface SqlQueryPaneProps {
  /** The stored composition (`entry.resource` is the ComposeDocument). */
  entry: { id: string; resource: Record<string, unknown>; activeNode?: string };
  /** The session's MeasureReports — what `measureReports` views read. */
  measureReports: Array<Record<string, unknown>> | null;
  /** Where those reports came from; null when the measure was never evaluated. */
  reportsProvenance: ReportsProvenance | null;
  /** Why composition is unavailable on this build, when it is. */
  composeUnavailable: string | null;
  /** Persist an edited document back into the workspace entry. */
  onChange: (doc: ComposeDocument) => void;
  /** Recalc delay in ms (0 = the CQL does not auto-recalculate; the canvas still runs its node, after a default delay). */
  recalcMs: number;
  /** True when the Cleanroom runs against a connected server (no in-browser engine). */
  connected?: boolean;
  onBusy?: (busy: boolean) => void;
  /** R24: the drawer chose another node (by label); the App stores it as the composition's active node. */
  onActiveNodeChange?: (label: string) => void;
  /** R24: "Add Query from Library…" asks for this node's JSON view (by label); null once served. */
  openJsonFor?: string | null;
  onJsonOpened?: () => void;
}

/** Two output tabs: there is no Diagnostics tab (R17) — errors and warnings are the notice block in the results. */
type OutputTab = "table" | "sql";
const OUTPUT_TABS: Array<[OutputTab, string]> = [
  ["table", "Output table"],
  ["sql", "SQL"],
];
/** The canvas's own debounce when the CQL recalc is off. */
const DEFAULT_RECALC_MS = 800;

const SOURCE_LABELS: Record<ComposeSource, string> = {
  dataset: "Dataset resources",
  measureReports: "MeasureReports (CQL output)",
};

/** The document as far as its SHAPE goes, ignoring validation problems; a persisted `compose: 1` document is read through the migration. */
export function parseComposeLeniently(resource: Record<string, unknown> | null): ComposeDocument | null {
  return resource ? migrateComposeDocument(resource) : null;
}

const BADGE: Record<NodeKind, string> = { view: "View", query: "Query" };
/** The label the rename rules allow for a node: the shared model's one rule (the drawer's rename asks the same). */
const kindOf = (node: ComposeNode): NodeKind => (isQueryNode(node) ? "query" : "view");
const isJsonObject = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);

/** The JSON a Query's JSON view shows: the same `sql` and `dependsOn` the SQL editor and the picker write. */
const queryTabJson = (node: ComposeNode): string =>
  isQueryNode(node) ? JSON.stringify({ kind: node.kind, sql: node.sql, dependsOn: node.dependsOn }, null, 2) : "";

export function SqlQueryPane({ entry, measureReports, reportsProvenance, composeUnavailable, onChange, recalcMs, connected = false, onBusy, onActiveNodeChange, openJsonFor = null, onJsonOpened }: SqlQueryPaneProps) {
  const doc = useMemo(() => parseComposeLeniently(entry.resource), [entry.resource]);
  const nodes = doc?.nodes ?? [];
  /** The open node is the composition's stored active node (the drawer's open row); a document without it opens its LAST node — the entry. */
  const activeLabel = doc ? composeActiveLabel(doc, entry.activeNode) : null;
  const activeIndex = activeLabel === null ? -1 : nodes.findIndex((n) => n.label === activeLabel);
  const activeNode = activeIndex >= 0 ? nodes[activeIndex] : undefined;
  const activeQuery = activeNode && isQueryNode(activeNode) ? activeNode : null;
  const target: NodeTarget = { kind: "node", index: activeIndex };
  const disabled = !!composeUnavailable || connected;

  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [jsonErrors, setJsonErrors] = useState<Record<number, string>>({});
  const [jsonMode, setJsonMode] = useState<Record<number, boolean>>({});
  const [outputTab, setOutputTab] = useState<OutputTab>("table");
  /** The code's share of the pane against the results (a flex-grow ratio, R14): 1.1 opens as the fixed layout did (220 px against 200 px). */
  const [codeRatio, setCodeRatio] = useState(1.1);
  const [result, setResult] = useState<ComposeSqlQueryResult | null>(null);
  /** What the footer says about the last run (null: no run yet). */
  const [ran, setRan] = useState<RunStatus | null>(null);
  /** The node whose rows the table shows — the last run that produced them. */
  const [rowsFrom, setRowsFrom] = useState<RowsFrom | null>(null);
  const [viewKinds, setViewKinds] = useState<ViewKinds>([]);
  /** Counts completed runs (the footer carries it as `data-run-seq`). */
  const [runSeq, setRunSeq] = useState(0);
  /** idle → scheduled (a run is behind the debounce) → running → idle. */
  const [phase, setPhase] = useState<"idle" | "scheduled" | "running">("idle");
  const [error, setError] = useState<string | null>(null);
  const busyRef = useRef(false);
  /** A change that arrived while a run was in flight: one more run follows, never a dropped edit. */
  const pendingRef = useRef(false);

  const commit = (mutate: (d: ComposeDocument) => void, resetsDrafts = false) => {
    if (!doc) return;
    const next = JSON.parse(JSON.stringify(doc)) as ComposeDocument;
    mutate(next);
    if (resetsDrafts) {
      setDrafts({});
      setJsonErrors({});
    }
    onChange(JSON.parse(serializeComposeDocument(next)) as ComposeDocument);
  };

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

  // The active tab is the node a run targets (owner: "it just follows whichever tab is active").
  const measureReportsJson = useMemo(() => JSON.stringify(measureReports ?? []), [measureReports]);
  const docJson = entry.resource ? JSON.stringify(entry.resource) : "";
  const delay = recalcMs > 0 ? recalcMs : DEFAULT_RECALC_MS;
  const canRun = doc !== null && !connected && !composeUnavailable && nodes.length > 0;
  useEffect(() => {
    if (!canRun) return;
    setPhase("scheduled");
    const t = setTimeout(() => void run(), delay);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
    // `stale` is a dependency in its own right: when the data outgrows the reports, the node re-runs and the banner shows.
  }, [docJson, measureReportsJson, reportsProvenance, reportsProvenance?.stale, canRun, activeIndex]);

  async function run(): Promise<void> {
    if (!doc || !activeNode || connected || composeUnavailable) return;
    if (busyRef.current) {
      // Served in order: this request runs when the one in flight has landed.
      pendingRef.current = true;
      return;
    }
    busyRef.current = true;
    onBusy?.(true);
    setPhase("running");
    setError(null);
    let env: ComposeSqlQueryResult;
    const node = activeNode;
    const nodeRef: NodeRef = { kind: kindOf(node), label: node.label };
    const started = performance.now();
    try {
      // ONE transport to the engine (lib/composeRun.ts): the source rule, the MeasureReports
      // checks and a thrown request all come back as this run's envelope — never a silent empty result.
      env = await runComposerNode(doc, target, { measureReports, reportsProvenance }, workerRequest, entry.id);
    } catch (e) {
      // The transport answers failures; anything that still escapes is reported as THIS run's, by name.
      env = thrownRun(result, composeTargetOfNode(node), node.label, e instanceof Error ? e.message : String(e)) as unknown as ComposeSqlQueryResult;
    }
    try {
    // A failed run never yields an empty table: the last good rows stay (plan §6.7 e)
    setResult((last) => (env.rows || !last?.rows ? env : { ...env, rows: last.rows, columns: last.columns }));
    if (env.rows) setRowsFrom({ ...nodeRef, rowCount: env.rows.length });
    setRan(env.ok ? { node: nodeRef, ok: true, rowCount: (env.rows ?? []).length, elapsedMs: performance.now() - started } : { node: nodeRef, ok: false, elapsedMs: performance.now() - started });
    setViewKinds(doc.nodes.map(kindOf));
    if (!env.ok) setError(env.diagnostics?.map((d) => d.message).join("; ") ?? "composition failed");
    } finally {
    setRunSeq((n) => n + 1);
      busyRef.current = false;
      onBusy?.(false);
      if (pendingRef.current) {
        pendingRef.current = false;
        setPhase("scheduled");
        setTimeout(() => void run(), 0);
      } else {
        setPhase("idle");
      }
    }
  }

  const setDependsOn = (index: number, base: string, on: boolean) => {
    commit((d) => {
      const node = d.nodes[index];
      if (!isQueryNode(node)) return;
      const has = node.dependsOn.includes(base);
      if (on && !has) node.dependsOn = [...node.dependsOn, base];
      if (!on && has) node.dependsOn = node.dependsOn.filter((l) => l !== base);
    });
    dropDraft(index);
  };

  // "Add Query from Library…" (the drawer's + menu) asks for the new node's JSON view: serve it once.
  const activeLabelNow = activeNode ? activeNode.label : null;
  useEffect(() => {
    if (!openJsonFor || openJsonFor !== activeLabelNow) return;
    setJsonMode((m) => ({ ...m, [activeIndex]: true }));
    onJsonOpened?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openJsonFor, activeLabelNow, activeIndex]);

  // ---- edits ---------------------------------------------------------------
  const setNodeSql = (index: number, sql: string) =>
    commit((d) => {
      const node = d.nodes[index];
      if (isQueryNode(node)) node.sql = sql;
    });

  const setNodeJson = (index: number, next: string) => {
    setDrafts((prev) => ({ ...prev, [index]: next }));
    let parsed: unknown;
    try {
      parsed = JSON.parse(next);
    } catch (e) {
      setJsonErrors((prev) => ({ ...prev, [index]: (e as Error).message }));
      return;
    }
    // A refusal found while applying the parsed value (set after `commit`, which must not interleave state writes).
    let refused: string | undefined;
    const queueJsonError = (_index: number, problem: string) => {
      refused = problem;
    };
    if (!isJsonObject(parsed)) {
      setJsonErrors((prev) => ({ ...prev, [index]: "a node definition is a JSON object" }));
      return;
    }
    setJsonErrors((prev) => {
      const rest = { ...prev };
      delete rest[index];
      return rest;
    });
    // A Library pasted here IS the Query (R19's codec, shared — not re-implemented): its `data` is the SQL, its
    // `depends-on` entries the dependencies; refused with the reason, never half-applied.
    commit((d) => {
      const node = d.nodes[index];
      if (!node) return;
      if (isLibraryResource(parsed)) {
        if (!isQueryNode(node)) {
          queueJsonError(index, "a Library is a Query — paste it into a Query's JSON, not a View's");
          return;
        }
        const decoded = decodeQueryLibrary(parsed, d, node.label);
        if (!decoded.ok) {
          queueJsonError(index, `Not a Library this composer can read: ${decoded.problem}`);
          return;
        }
        const before = node.label;
        applyQueryLibrary(d, node, decoded.value);
        // The Library may have renamed the node: the drawer's open row follows.
        if (node.label !== before) onActiveNodeChange?.(node.label);
        return;
      }
      if (isQueryNode(node)) {
        if (typeof parsed.sql === "string") node.sql = parsed.sql;
        if (Array.isArray(parsed.dependsOn)) node.dependsOn = parsed.dependsOn.filter((x): x is string => typeof x === "string");
      } else {
        node.viewDefinition = parsed;
      }
    });
    if (refused) {
      const problem: string = refused;
      setJsonErrors((prev) => ({ ...prev, [index]: problem }));
      return;
    }
  };

  const exportNode = () => {
    if (!doc || !activeNode) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(composeNodeBundle(activeNode, doc), null, 2)], { type: "application/fhir+json" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = composeBundleFileName(activeNode, doc);
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  const others = activeIndex >= 0 ? nodes.filter((_, j) => j !== activeIndex) : [];
  const dependsButton = useRef<HTMLButtonElement | null>(null);
  const [dependsOpen, setDependsOpen] = useState(false);
  const [dependsSearch, setDependsSearch] = useState("");
  /** The picker lists a few nodes and a "+N more" row (R15); the row expands the rest, until the picker closes or the search changes. */
  const [dependsExpanded, setDependsExpanded] = useState(false);
  const dependsMenu = useAnchoredMenu(dependsOpen, dependsButton, "sqlquery-depends-menu", () => setDependsOpen(false));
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
  // A dependency that names no node any more (the node was removed or renamed): still ticked, so it can be unticked here.
  const missing = activeQuery ? activeQuery.dependsOn.filter((label) => !nodes.some((n) => n.label === label) && matches(label)) : [];

  if (!doc) {
    return (
      <section className="pane view-pane" data-testid="sqlquery-pane">
        <div className="pane-error">This composition is not a valid composition document.</div>
      </section>
    );
  }

  const diagnostics = result?.diagnostics ?? [];
  const errors = diagnostics.filter((d) => d.severity === "error");
  const generate = result?.steps.generate;
  const ranReport = result ? howItRan(result, viewKinds, ran?.node?.kind === "query" ? ran.node.label : undefined) : null;
  const line = statusLine(ran, rowsFrom);

  return (
    <section className="pane view-pane sqlquery-pane" data-testid="sqlquery-pane" data-composition={entry.id}>

      <p className="sqlquery-doctrine" data-testid="sqlquery-doctrine">
        Views in the Views drawer run over <strong>MeasureReports only</strong>. A composition is a separate kind: every View states what it reads — the
        dataset&apos;s raw resources, or the CQL&apos;s MeasureReports — and says so on its tab.
      </p>
      {composeUnavailable && (
        <div className="pane-error" role="alert" data-testid="sqlquery-unavailable">
          This build cannot compose: {composeUnavailable}. The composition is shown read-only — it never shows an empty table.
        </div>
      )}
      {error && !result?.reports?.missing && (
        <div className="pane-error" data-testid="sqlquery-error">
          {error}
        </div>
      )}
      {result?.reports?.missing && (
        <div className="pane-error" role="alert" data-testid="sqlquery-reports-missing">
          {error ?? "No MeasureReports in this session — evaluate the measure first."}
        </div>
      )}
      {result?.reports?.stale && !result.reports.missing && (
        <div className="pane-error sqlquery-warning" role="status" data-testid="sqlquery-reports-stale">
          MeasureReports are from the evaluation at {new Date(result.reports.evaluated_at ?? "").toLocaleTimeString()} — the CQL or the dataset changed since. Re-evaluate the
          measure to refresh them.
        </div>
      )}
      {connected && (
        <div className="pane-error" data-testid="sqlquery-unsupported">
          Composition runs in the browser. It is not available while the Cleanroom is connected to a server.
        </div>
      )}
      {generate?.status === "failed" ? (
        <div className="pane-error" role="alert" data-testid="sqlquery-generate-error">
          {generate.failed?.error_type ?? "Error"}: {result?.diagnostics[0]?.message}
        </div>
      ) : null}
      {activeNode ? (
        <div className="sqlquery-view-bar" data-testid="sqlquery-view-bar">
          {activeQuery ? (
            <>
              <span className="sqlquery-mode" role="group" aria-label="Edit as">
                <button
                  type="button"
                  className={jsonMode[activeIndex] ? "" : "active"}
                  aria-pressed={!jsonMode[activeIndex]}
                  onClick={() => {
                    // A VALID draft is already the document's (it committed as I typed) and is dropped with the view, so
                    // the JSON I see next is the node's — SQL edits included. An invalid one stays (R16/R17).
                    if (!(activeIndex in jsonErrors)) dropDraft(activeIndex);
                    setJsonMode((m) => ({ ...m, [activeIndex]: false }));
                  }}
                  data-testid="sqlquery-mode-sql"
                >
                  SQL
                </button>
                <button
                  type="button"
                  className={jsonMode[activeIndex] ? "active" : ""}
                  aria-pressed={!!jsonMode[activeIndex]}
                  onClick={() => {
                    // The JSON view opens on the node's definition — or on the JSON I was still writing: a draft (valid
                    // or not) is never thrown away by the switch (R16/R17).
                    setJsonMode((m) => ({ ...m, [activeIndex]: true }));
                  }}
                  data-testid="sqlquery-mode-json"
                >
                  JSON
                </button>
              </span>
              <button
                type="button"
                className="sqlquery-depends"
                ref={dependsButton}
                aria-haspopup="listbox"
                aria-expanded={dependsOpen}
                onClick={() => setDependsOpen((open) => !open)}
                data-testid="sqlquery-depends"
                disabled={disabled}
              >
                Depends on: {activeQuery.dependsOn.length ? activeQuery.dependsOn.join(", ") : "nothing"} ▾
              </button>
              {dependsOpen
                ? createPortal(
                    <div className="sqlquery-depends-menu" role="listbox" aria-multiselectable="true" aria-label="Depends on" data-testid="sqlquery-depends-menu" ref={dependsMenu.ref} style={dependsMenu.style} onKeyDown={(e) => dependsMenu.onKeyDown(e)}>
                      {others.length > 6 ? (
                        <input
                          className="sqlquery-depends-search"
                          type="search"
                          placeholder="Find a node…"
                          aria-label="Find a node"
                          value={dependsSearch}
                          onChange={(e) => {
                            setDependsSearch(e.target.value);
                            setDependsExpanded(false);
                          }}
                          data-testid="sqlquery-depends-search"
                        />
                      ) : null}
                      {others.length === 0 ? <div className="sqlquery-depends-none">no other node yet — add one with +</div> : null}
                      {others.length > 0 && candidates.length === 0 ? <div className="sqlquery-depends-none">no node matches</div> : null}
                      {missing.map((label) => (
                        <button key={label} type="button" role="option" className="sqlquery-depends-item sqlquery-depends-missing" aria-selected="true" data-kind="missing" data-testid={`sqlquery-depends-on-${label}`} onClick={() => setDependsOn(activeIndex, label, false)}>
                          <span className="sqlquery-tab-kind sqlquery-tab-kind-missing">Gone</span> {label} ✓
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
                            className="sqlquery-depends-item"
                            aria-selected={selected}
                            data-kind={kind}
                            data-testid={`sqlquery-depends-on-${String(other.label)}`}
                            ref={other === visibleOthers[0] ? dependsMenu.firstItem : undefined}
                            onClick={() => setDependsOn(activeIndex, String(other.label), !selected)}
                          >
                            <span className={`sqlquery-tab-kind sqlquery-tab-kind-${kind}`}>{BADGE[kind]}</span> {String(other.label)}
                            {selected ? " ✓" : ""}
                          </button>
                        );
                      })}
                      {pickerWindow.hiddenCount > 0 ? (
                        <button key=":more" type="button" role="option" className="sqlquery-depends-item sqlquery-depends-more" aria-label={moreLabel(pickerWindow.hiddenCount)} data-testid="sqlquery-depends-more" onClick={() => setDependsExpanded(true)}>
                        {moreLabel(pickerWindow.hiddenCount)}
                        </button>
                      ) : null}
                    </div>,
                    getPortalHost(),
                  )
                : null}
            </>
          ) : isViewNode(activeNode) ? (
            <label>
              Reads{" "}
              <select value={activeNode.source ?? ""} onChange={(e) => commit((d) => void Object.assign(d.nodes[activeIndex], { source: e.target.value as ComposeSource }))} aria-label="Which resources this view reads" data-testid="sqlquery-view-source" disabled={disabled}>
                <option value="" disabled>
                  choose a table
                </option>
                <option value="dataset">{SOURCE_LABELS.dataset}</option>
                <option value="measureReports">{SOURCE_LABELS.measureReports}</option>
              </select>
            </label>
          ) : null}
          {activeNode && isViewNode(activeNode) ? <span className="pane-meta">{String(activeNode.viewDefinition.resource)}</span> : null}
          <button type="button" data-testid="sqlquery-export" onClick={exportNode} title={`Export ${String(activeNode.label)} as a FHIR Bundle`}>
            Export {String(activeNode.label)}
          </button>
        </div>
      ) : null}
      {nodes.length === 0 ? <div className="pane-empty">This composition has no nodes yet — add a View or a Query from the Views drawer&apos;s + Node menu.</div> : null}
      {activeQuery && jsonMode[activeIndex] ? (
        <textarea
          className="vd-editor sqlquery-editor"
          style={{ flex: `${codeRatio} 1 0%` }}
          data-testid="sqlquery-view-editor"
          value={drafts[activeIndex] ?? queryTabJson(activeQuery)}
          onChange={(e) => setNodeJson(activeIndex, e.target.value)}
          spellCheck={false}
          wrap="soft"
          readOnly={disabled}
          aria-label={`Query ${String(activeQuery.label)} as JSON`}
        />
      ) : activeQuery ? (
        <textarea
          className="vd-editor sqlquery-editor"
          style={{ flex: `${codeRatio} 1 0%` }}
          data-testid="sqlquery-sql-editor"
          value={activeQuery.sql}
          onChange={(e) => setNodeSql(activeIndex, e.target.value)}
          spellCheck={false}
          wrap="off"
          readOnly={disabled}
          aria-label={`Query ${String(activeQuery.label)}`}
        />
      ) : activeNode && isViewNode(activeNode) ? (
        <textarea
          className="vd-editor sqlquery-editor"
          style={{ flex: `${codeRatio} 1 0%` }}
          data-testid="sqlquery-view-editor"
          value={drafts[activeIndex] ?? JSON.stringify(activeNode.viewDefinition, null, 2)}
          onChange={(e) => setNodeJson(activeIndex, e.target.value)}
          spellCheck={false}
          wrap="soft"
          readOnly={disabled}
          aria-label={`View ${String(activeNode.label)}`}
        />
      ) : null}
      {activeIndex >= 0 && jsonErrors[activeIndex] ? (
        <div className="pane-error" role="alert" data-testid="sqlquery-json-error">
          Not valid JSON yet: {jsonErrors[activeIndex]}
        </div>
      ) : null}
      {/* The code | results boundary (R14): the app's Splitter, laid out flat; its ratio is the code's share. */}
      <Splitter value={codeRatio} onChange={setCodeRatio} orientation="horizontal" min={0.3} max={3} testid="sqlquery-splitter" label="Resize code and output (arrow keys)" />
      <div className="sqlquery-output" data-testid="sqlquery-output" style={{ flex: "1 1 0%", marginTop: 0 }}>
        <div className="sqlquery-output-tabs" role="tablist" aria-label="Composition output">
          {OUTPUT_TABS.map(([tab, label]) => (
            <button type="button" role="tab" key={tab} id={`sq-${entry.id}-out-${tab}`} aria-selected={outputTab === tab} className={outputTab === tab ? "active" : ""} onClick={() => setOutputTab(tab)} data-testid={`sqlquery-out-tab-${tab}`}>
              {label}
            </button>
          ))}
        </div>
        <div className="sqlquery-output-body" data-testid={`sqlquery-out-${outputTab}`}>
          {/* Every tab's body is always rendered and hidden by the tab, so the run detail stays assertable. */}
          <div hidden={outputTab !== "table"}>
            {/* Every error and warning of the last run, ABOVE the table (R17): severity · code — message. A clean run shows no block. */}
            {diagnostics.length ? (
              <ul className="sqlquery-notice" data-testid="sqlquery-diagnostics" role={errors.length ? "alert" : "status"} data-node={ran?.node ? `${ran.node.kind === "query" ? "Query" : "View"} ${ran.node.label}` : ""}>
                {diagnostics.map((d, i) => (
                  <li key={i} className={d.severity === "error" ? "pane-error" : "sqlquery-warning"} data-testid="sqlquery-notice-row" data-severity={d.severity === "error" ? "error" : "warning"}>
                    <strong>{d.severity === "error" ? "error" : "warning"}</strong>
                    {d.code ? ` · ${d.code}` : ""} — {d.message}
                  </li>
                ))}
              </ul>
            ) : null}
            {result?.rows ? (
              <div className="results-table-wrap">
                <table className="results-table" data-testid="sqlquery-table">
                  <thead>
                    <tr>
                      {(result.columns ?? []).map((c) => (
                        <th key={c}>{c}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {result.rows.map((row, i) => (
                      <tr key={i}>
                        {(result.columns ?? []).map((c) => (
                          <td key={c}>{row[c] === null || row[c] === undefined ? "" : String(row[c])}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="pane-empty">{errors.length ? "The composition did not run." : "Not run yet."}</div>
            )}
            {/* The run's status: ONE quiet line under the table (plan §6.9 c) — the journeys' run signal (`data-run-seq`). */}
            <div
              className="sqlquery-status"
              role="status"
              data-testid="compose-status"
              data-run-seq={runSeq}
              data-status={ran ? (ran.ok ? "ok" : "failed") : "not_run"}
              data-target={ran?.node?.label ?? ""}
              data-kind={ran?.node?.kind ?? ""}
              data-running={phase !== "idle"}
            >
              <span data-testid="compose-status-line">{line}</span>
              {ran && !ran.ok ? <span className="sqlquery-rerun-hint"> · Edit the node, or switch tabs and back, to run again</span> : null}
            </div>
          </div>
          <div hidden={outputTab !== "sql"}>
            {result?.sql ? (
              <pre className="sqlquery-sql" data-testid="sqlquery-sql">
                {result.sql}
              </pre>
            ) : (
              <div className="pane-empty">The SQL shows once the composition has generated.</div>
            )}
            {/* The three steps and the counters, under the SQL (R17): information, not a diagnostic. */}
          <section className="compose-how-it-ran" data-testid="compose-how-it-ran" aria-label={HOW_IT_RAN_TITLE}>
              <h3>{HOW_IT_RAN_TITLE}</h3>
              {!ranReport ? (
                <p className="compose-run-note">Not run yet.</p>
              ) : (
                <>
                  <div className="compose-run-step" data-testid="compose-step-generate" data-status={ranReport.generate.status}>
                    {ranReport.generate.line}
                  </div>
                  {ranReport.createSql.map((v) => (
                    <pre className="compose-create-sql" data-testid={`compose-create-sql-${v.label}`} key={v.label}>
                      {v.create_sql}
                    </pre>
                  ))}
                  <div className="compose-run-step" data-testid="compose-step-create" data-status={ranReport.create.status}>
                    {ranReport.create.line}
                  </div>
                  {ranReport.create.status === "not_run" ? (
                    <span className="sqlquery-create-summary" data-testid="sqlquery-create-summary">
                      {ranReport.create.summary}
                    </span>
                  ) : (
                    <details className="sqlquery-create-list" data-testid="sqlquery-create-list">
                      <summary data-testid="sqlquery-create-summary">{ranReport.create.summary}</summary>
                      <ul>
                        {ranReport.create.held.map((v) => (
                          <li key={v.label}>
                            <strong>{v.label}</strong> ({v.columns.length}): {v.columns.join(", ")}
                          </li>
                        ))}
                      </ul>
                    </details>
                  )}
                  <div className="compose-run-step" data-testid="compose-step-execute" data-status={ranReport.execute.status}>
                    {ranReport.execute.line}
                  </div>
                  <div className="sqlquery-cache-report" data-testid="compose-cache-report" data-first-run={String(ranReport.firstRun)} data-run-seq={runSeq}>
                    {ranReport.report}
                  </div>
                </>
              )}
            </section>
          </div>
        </div>
      </div>
    </section>
  );
}
