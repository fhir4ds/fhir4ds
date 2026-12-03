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
 */

import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent, type RefObject } from "react";
import { createPortal } from "react-dom";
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
  type ComposeSource,
} from "../../../shared/compose/composeDocument";
import { focusedElementOf } from "../../../shared/compose/focusedElement";
import { getPortalHost } from "../../../shared/compose/portalHost";
import { composeTargetOfNode, type NodeTarget } from "../../../shared/compose/composeSteps";
import { HOW_IT_RAN_TITLE, howItRan, thrownRun, type ViewKinds } from "../../../shared/compose/composeReport";
import { moreLabel, windowPicker } from "../../../shared/compose/pickerWindow";
import { statusLine, type NodeKind, type NodeRef, type RowsFrom, type RunStatus } from "../../../shared/compose/composeStatus";
import { workerRequest } from "./BootOverlay";
import { Splitter } from "./Splitter";
import type { ComposeSqlQueryResult, ReportsProvenance } from "../lib/protocol";

export interface SqlQueryPaneProps {
  /** The stored composition (`entry.resource` is the ComposeDocument). */
  entry: { id: string; resource: Record<string, unknown> };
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
const kindOf = (node: ComposeNode): NodeKind => (isQueryNode(node) ? "query" : "view");
const isJsonObject = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);

/** The JSON a Query's JSON view shows: the same `sql` and `dependsOn` the SQL editor and the picker write. */
const queryTabJson = (node: ComposeNode): string =>
  isQueryNode(node) ? JSON.stringify({ kind: node.kind, sql: node.sql, dependsOn: node.dependsOn }, null, 2) : "";

/** The label's problem for THIS document: the sql-name rule, and no two nodes under one label. */
function labelProblem(label: string, nodes: ReadonlyArray<ComposeNode>, index: number): string | null {
  const own = composeLabelProblem(label);
  if (own) return own;
  return nodes.some((other, j) => j !== index && other.label === label)
    ? `Another node is already called "${label}" — each node needs its own label (it is a table name).`
    : null;
}

/**
 * A menu that renders through a portal and floats `position: fixed` beside
 * its anchor button (below, right-aligned; flipped above when there is no
 * room below) — nothing in the DOM clips it. It closes on Escape, on Tab, on
 * a pointer press outside, and when a scroll takes its anchor out of view;
 * any other scroll or resize re-places it.
 */
function useAnchoredMenu(
  open: boolean,
  anchor: RefObject<HTMLElement | null>,
  testId: string,
  close: () => void,
): { ref: RefObject<HTMLDivElement | null>; style: CSSProperties; firstItem: RefObject<HTMLButtonElement | null>; onKeyDown: (e: ReactKeyboardEvent<HTMLDivElement>) => void } {
  const ref = useRef<HTMLDivElement | null>(null);
  const firstItem = useRef<HTMLButtonElement | null>(null);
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
    menu.style.visibility = "visible";
    setStyle({ position: "fixed", left, top, visibility: "visible" });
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
    // The focused item WHERE the menu lives: inside a shadow root `document.activeElement` is the HOST.
    const at = items.findIndex((el) => el === focusedElementOf(ref.current));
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
      const target = e.target instanceof Element ? e.target : null;
      if (target?.closest(`[data-testid="${testId}"]`) || (target && anchor.current?.contains(target))) return;
      close();
    };
    // Any scroll (the page, a pane, an editor) can move the anchor: follow it; close only when it left the viewport.
    const onScroll = () => place();
    // On the document, capturing: the Cleanroom's own Escape/arrow shortcuts cannot swallow the menu's keys.
    const onDocKey = (e: KeyboardEvent) => {
      // Only while focus is in the menu (or on its anchor, for Escape); any other key target is left alone.
      const inMenu = ref.current !== null && ref.current.contains(focusedElementOf(ref.current));
      const onAnchor = anchor.current !== null && focusedElementOf(anchor.current) === anchor.current;
      if (!inMenu && !(onAnchor && e.key === "Escape")) return;
      onKey(e);
      // Handled here once: React's onKeyDown must not handle it a second time.
      e.stopPropagation();
    };
    document.addEventListener("keydown", onDocKey, true);
    window.addEventListener("pointerdown", onPointer);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onScroll);
    return () => {
      document.removeEventListener("keydown", onDocKey, true);
      window.removeEventListener("pointerdown", onPointer);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", onScroll);
    };
  }, [open, testId]); // eslint-disable-line react-hooks/exhaustive-deps

  const onKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => onKey(e);
  return { ref, style, firstItem, onKeyDown };
}

export function SqlQueryPane({ entry, measureReports, reportsProvenance, composeUnavailable, onChange, recalcMs, connected = false, onBusy }: SqlQueryPaneProps) {
  const doc = useMemo(() => parseComposeLeniently(entry.resource), [entry.resource]);
  const nodes = doc?.nodes ?? [];
  /** The open tab, by label. `null` opens the LAST node — a composition's entry. */
  const [activeLabel, setActiveLabel] = useState<string | null>(null);
  const wanted = activeLabel === null ? -1 : nodes.findIndex((n) => n.label === activeLabel);
  const activeIndex = nodes.length === 0 ? -1 : wanted >= 0 ? wanted : nodes.length - 1;
  const activeNode = activeIndex >= 0 ? nodes[activeIndex] : undefined;
  const activeQuery = activeNode && isQueryNode(activeNode) ? activeNode : null;
  const target: NodeTarget = { kind: "node", index: activeIndex };
  const disabled = !!composeUnavailable || connected;

  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [jsonErrors, setJsonErrors] = useState<Record<number, string>>({});
  const [labelDrafts, setLabelDrafts] = useState<Record<number, string>>({});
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
      setLabelDrafts({});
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
    const node = activeNode;
    const nodeRef: NodeRef = { kind: kindOf(node), label: node.label };
    const started = performance.now();
    try {
      const resp = await workerRequest({
        type: "compose_sqlquery",
        compose: doc,
        stop_after: "execute",
        target,
        composition_id: entry.id,
        measure_reports: { reports: measureReports, provenance: reportsProvenance },
      });
      // A handler that threw answers { ok: false, error } with no envelope: say that, not "undefined is not valid JSON".
      if (resp?.ok === false) throw new Error(typeof resp.error === "string" ? resp.error : "the engine worker did not answer this run");
      const env = JSON.parse((resp as { envelope: string }).envelope) as ComposeSqlQueryResult;
      // A failed run never yields an empty table: the last good rows stay (plan §6.7 e).
      setResult((last) => (env.rows || !last?.rows ? env : { ...env, rows: last.rows, columns: last.columns }));
      if (env.rows) setRowsFrom({ ...nodeRef, rowCount: env.rows.length });
      setRan(env.ok ? { node: nodeRef, ok: true, rowCount: (env.rows ?? []).length, elapsedMs: performance.now() - started } : { node: nodeRef, ok: false, elapsedMs: performance.now() - started });
      setViewKinds(doc.nodes.map(kindOf));
      if (!env.ok) setError(env.diagnostics?.map((d) => d.message).join("; ") ?? "composition failed");
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e);
      setError(message);
      // The request itself threw: THIS run is reported as the run that could not happen — on a first
      // run too (RV-A3-06), never the previous run's "Execute — ok" (REV-103).
      const failed = thrownRun(result, composeTargetOfNode(node), node.label, message) as unknown as ComposeSqlQueryResult;
      setResult((last) => (last ? { ...last, ...failed } : failed));
      setRan({ node: nodeRef, ok: false, elapsedMs: performance.now() - started });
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
    if (!isJsonObject(parsed)) {
      setJsonErrors((prev) => ({ ...prev, [index]: "a node definition is a JSON object" }));
      return;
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
        if (typeof parsed.sql === "string") node.sql = parsed.sql;
        if (Array.isArray(parsed.dependsOn)) node.dependsOn = parsed.dependsOn.filter((x): x is string => typeof x === "string");
      } else {
        node.viewDefinition = parsed;
      }
    });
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
    if (nodes[index].label !== label) {
      commit((d) => {
        const node = d.nodes[index];
        const before = node.label;
        node.label = label;
        // The canonical identifies the node; it follows the table name.
        node.resource = resourceForLabel(node, label);
        // A dependency names a node by its label: every node that depends on this one follows the rename.
        for (const other of d.nodes) if (isQueryNode(other)) other.dependsOn = other.dependsOn.map((l) => (l === before ? label : l));
      });
      if (index === activeIndex) setActiveLabel(label);
    }
  };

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

  const removeNode = (index: number) => {
    commit((d) => {
      d.nodes.splice(index, 1);
    }, true);
    setActiveLabel(null);
  };

  const addNode = (make: (existing: ReadonlyArray<ComposeNode>) => ComposeNode) => {
    const node = make(nodes);
    commit((d) => {
      // In the Cleanroom a View states its table from the start; the bar's "Reads" selector shows (and can change) that choice.
      if (isViewNode(node) && node.source === undefined) node.source = "dataset";
      d.nodes.push(node);
    }, true);
    setAddOpen(false);
    addButton.current?.focus();
    setActiveLabel(node.label);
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

  const addButton = useRef<HTMLButtonElement | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const addMenu = useAnchoredMenu(addOpen, addButton, "sqlquery-add-menu", () => setAddOpen(false));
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
  const labelProblemNow = activeNode ? labelProblem(activeIndex in labelDrafts ? labelDrafts[activeIndex] : activeNode.label, nodes, activeIndex) : null;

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
    <section className="pane view-pane sqlquery-pane" data-testid="sqlquery-pane">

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
      <div className="sqlquery-tabs" role="tablist" aria-label="Composition nodes" data-testid="sqlquery-tabs">
        {nodes.map((node, i) => {
          const kind = kindOf(node);
          const label = String(node.label);
          const isActive = i === activeIndex;
          return (
            <button
              type="button"
              role="tab"
              key={label}
              id={`sq-${entry.id}-tab-${i}`}
              aria-selected={isActive}
              aria-label={`${BADGE[kind]} ${label}`}
              className={`${isActive ? "active" : ""} sqlquery-tab-kind-${kind}`}
              onClick={() => setActiveLabel(label)}
              data-testid={kind === "view" ? `sqlquery-tab-view-${label}` : `sqlquery-tab-query-${label}`}
              data-kind={kind}
              data-source={isViewNode(node) ? (node.source ?? "") : undefined}
              title={isViewNode(node) ? `View — ${SOURCE_LABELS[node.source ?? "dataset"]}` : `Query — depends on ${node.dependsOn.join(", ") || "nothing"}`}
            >
              <span className="sqlquery-tab-kind">{BADGE[kind]}</span> {label}
              {isViewNode(node) ? <span className="sqlquery-tab-source">{node.source ? SOURCE_LABELS[node.source] : "source unset"}</span> : null}
            </button>
          );
        })}
        <span className="sqlquery-add-root" data-testid="sqlquery-add-root">
          <button
            type="button"
            className="sqlquery-add"
            ref={addButton}
            aria-haspopup="menu"
            aria-expanded={addOpen}
            aria-label="Add a View or a Query"
            onClick={() => setAddOpen((open) => !open)}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " " || e.key === "ArrowDown") {
                e.preventDefault();
                setAddOpen(true);
              }
            }}
            data-testid="sqlquery-add"
            title="Add a View or a Query to the composition"
            disabled={disabled}
          >
            +
          </button>
        </span>
      </div>
      {addOpen
        ? createPortal(
            <div className="sqlquery-add-menu" role="menu" aria-label="Add a View or a Query" data-testid="sqlquery-add-menu" ref={addMenu.ref} style={addMenu.style} onKeyDown={(e) => addMenu.onKeyDown(e)}>
              <button type="button" role="menuitem" className="sqlquery-add-item" onClick={() => addNode(newComposeView)} data-testid="sqlquery-add-view" ref={addMenu.firstItem}>
                Add View…
              </button>
              <button type="button" role="menuitem" className="sqlquery-add-item" onClick={() => addNode(newComposeQuery)} data-testid="sqlquery-add-query">
                Add Query… <span className="sqlquery-add-hint">over the Views and Queries it depends on</span>
              </button>
            </div>,
            getPortalHost(),
          )
        : null}
      {activeNode ? (
        <div className="sqlquery-view-bar" data-testid="sqlquery-view-bar">
          <label>
            Table name{" "}
            <input
              value={activeIndex in labelDrafts ? labelDrafts[activeIndex] : String(activeNode.label)}
              onChange={(e) => onLabelInput(activeIndex, e.target.value)}
              aria-label="Table name the SQL references"
              aria-invalid={labelProblemNow !== null}
              aria-describedby={labelProblemNow ? "sq-label-problem" : undefined}
              data-testid="sqlquery-view-label"
              disabled={disabled}
              spellCheck={false}
            />
          </label>
          {labelProblemNow ? (
            <span className="sqlquery-label-problem" id="sq-label-problem" role="alert" data-testid="sqlquery-label-problem">
              {labelProblemNow}
            </span>
          ) : null}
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
          <button type="button" data-testid="sqlquery-remove-view" onClick={() => removeNode(activeIndex)} disabled={disabled}>
            Remove
          </button>
          <button type="button" data-testid="sqlquery-export" onClick={exportNode} title={`Export ${String(activeNode.label)} as a FHIR Bundle`}>
            Export {String(activeNode.label)}
          </button>
        </div>
      ) : null}
      {nodes.length === 0 ? <div className="pane-empty">Add a View or a Query</div> : null}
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
              <div className="pane-empty">              {errors.length ? "The composition did not run." : "Not run yet."}</div>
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
