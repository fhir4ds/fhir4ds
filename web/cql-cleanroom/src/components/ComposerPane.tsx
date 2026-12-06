/**
 * ComposerPane — the CQL Cleanroom's HOST for the shared node surface
 * (`@fhir4ds/compose-ui`, R21 as corrected by R24).
 *
 * R24 (owner 2026-12-03): the composition's NODE TABS live in the LEFT pane —
 * the Views drawer lists the open composition's Views and Queries, the `+`
 * menu sits in that drawer's toolbar, and picking a node opens it in the MAIN
 * area. So this host mounts `ComposePane` with NO `tabs` slot: the shared pane
 * renders everything about the SELECTED node (its bar, the SQL | JSON editor
 * with one Monaco, the dependency picker and its R22 badges, the code | output
 * split, the notice block above the table, the SQL tab with "How this ran" and
 * the footer status line) exactly as the viewing room does.
 *
 * What stays the Cleanroom's own, and lives here:
 *
 *  - **The document text ⇄ the stored entry.** The persisted composition
 *    (`entry.resource`) is the source of truth; every edit is committed back
 *    through `onChange`, and a document written from OUTSIDE the pane (the
 *    drawer's add / rename / remove) is adopted. A half-typed document stays
 *    editable — the RUN refuses it, through the transport, with a diagnostic.
 *  - **The active node.** `entry.activeNode` (written by the drawer row) is the
 *    node the main area shows; the pane's own renames report back
 *    (`onActiveNodeChange`).
 *  - **Running.** The debounce, the serial queue, the "run again" key and the
 *    envelope are the app's (`lib/composeRun.ts` = `runComposerNode`: the
 *    per-View source rule, absent MeasureReports fail, stale MeasureReports
 *    warn, a thrown request is that run's failure). R30: the envelope lives in
 *    the APP (`run` in, `onRunResult` up), because the Cleanroom shows results
 *    in its console — the pane here renders the editor alone (`showOutput`
 *    false) and the console renders the same notice, table and status line.
 *  - **The per-View source selector** (`nodeBarExtra`): the one addition to the
 *    shared bar. It edits `node.source`; `composeSourcePlan` stays the single
 *    definition of the rule (the worker applies the same function).
 *  - **"Add Query from Library…"** (the drawer's `+` menu): the new node opens
 *    on its JSON view, where a pasted Library becomes the Query.
 *
 * Replaces `SqlQueryPane.tsx` (deleted with the shared pane's adoption).
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ComposePane, type ComposeEditorState, type ComposePaneHandle, type RunEnvelope } from "@fhir4ds/compose-ui";
import {
  isQueryNode,
  isViewNode,
  migrateComposeDocument,
  serializeComposeDocument,
  type ComposeDocument,
} from "../../../shared/compose/composeDocument";
import { composeTargetOfNode, type NodeTarget } from "../../../shared/compose/composeSteps";
import type { NodeRef } from "../../../shared/compose/composeStatus";
import { thrownRun } from "../../../shared/compose/composeReport";
import { NODE_ROW_CAP, runComposerNode } from "../lib/composeRun";
import { composeActiveLabel } from "../lib/navSections";
import { MEASURE_REPORT_READ, MEASURE_REPORT_TYPE, readTargetOf, readValueOf, readsChoices } from "../lib/readsChoice";
import { viewResourceOfNode } from "../lib/canvas";
import { workerRequest } from "./BootOverlay";
import type { ComposeConceptsInput, ComposeSqlQueryResult, DatasetSpec, ReportsProvenance } from "../lib/protocol";

export interface ComposerPaneProps {
  /** The stored composition (`entry.resource` is the ComposeDocument). */
  entry: { id: string; resource: Record<string, unknown>; activeNode?: string };
  /**
   * The identity of the document currently loaded into this entry. The canvas entry id is the constant
   * `vd_canvas` for every workspace, so a load must move THIS value or the pane keeps the previous
   * document's drafts (REV-W-002).
   */
  documentId?: string;
  /** Moves with a load too: the pane's mount key (editors' models, the opened output view). */
  resetKey?: string;
  /** The session's MeasureReports — what a `measureReports` View reads. */
  measureReports: Array<Record<string, unknown>> | null;
  /**
   * The workspace's loaded resources — what a `dataset` View reads. Sent with the run only when a View of
   * it reads them (lib/composeRun.ts decides from the same source plan the worker applies).
   */
  dataset?: DatasetSpec | null;
  /**
   * A CQL evaluation is armed or in flight, so those reports are about to be replaced. A View
   * that reads them must not run yet (owner batch 2, 2026-12-04 — see the run effect).
   */
  reportsPending?: boolean;
  /** The loaded data's resource types, with how many of each — the View's "reads" choices. */
  resourceTypeCounts?: Array<{ type: string; count: number }>;
  /**
   * The session a run's remote-file copies belong to (owner, 2026-12-04). The worker materialises a
   * declared remote file ONCE per session and drops the copies when this changes.
   */
  remoteSession?: string;
  /**
   * The dataset's concept-map input (owner, 2026-12-05): the codes its resources carry and the identity the
   * resolution is cached under. Sent with a run whose document declares a `source`, so a node that reads
   * `concept_map_translations` can never run before the table exists.
   */
  concepts?: ComposeConceptsInput | null;
  /** Where those reports came from; null when the measure was never evaluated. */
  reportsProvenance: ReportsProvenance | null;
  /** Why composition is unavailable on this build, when it is. */
  composeUnavailable: string | null;
  /** Persist an edited document back into the workspace entry. */
  onChange: (doc: ComposeDocument) => void;
  /** Recalc delay in ms (0 = the CQL does not auto-recalculate; a composition run is cheap, so it keeps its own delay). */
  recalcMs: number;
  /** True when the Cleanroom runs against a connected server (no in-browser engine). */
  connected?: boolean;
  onBusy?: (busy: boolean) => void;
  /** R24: the pane renamed/reopened the node it shows; the App stores it as the composition's active node. */
  onActiveNodeChange?: (label: string) => void;
  /** R24: "Add Query from Library…" asks for this node's JSON view (by label); null once served. */
  openJsonFor?: string | null;
  onJsonOpened?: () => void;
  /** R30: the last run's envelope, held by the app (the console renders it). */
  run: RunEnvelope;
  /** R30: a completed run, reported up. */
  onRunResult: (envelope: RunEnvelope) => void;
  /**
   * Owner batch 3 (2026-12-04): a run for the open node is scheduled, waiting for the session's
   * MeasureReports, or in flight — its result has not landed yet. The App uses it to keep the
   * console from showing the CQL evaluation's rows first and this node's rows second (one load,
   * one settled result). Cleared when the run lands, when there is nothing to run, or on unmount.
   */
  /**
   * A run is pending (and, when it is, the node it targets). `progress` is what that run is doing with a
   * size RIGHT NOW — a declared remote file's transfer — so an app that renders the results elsewhere
   * (the Cleanroom's console) can show it beside the spinner; null when there is nothing to report.
   */
  onRunPending?: (pending: boolean, node?: NodeRef | null, progress?: string | null) => void;
}

/**
 * RV-T4C-03: the console renders node rows with the SHARED table, which has no
 * pager (the retired View pane's `PaginatedTable` went with it). A View over a
 * large workspace is one row per patient, so the run is capped the way the
 * viewing room's engine caps its result — and it SAYS so, in the notice block,
 * never a silent cut. The cap itself lives in `lib/composeRun.ts` because the
 * ENGINE applies it too (one row past it reaches the app, which is how this
 * knows the result was larger).
 */

/** The canvas's own debounce when the CQL recalc is off. */
const DEFAULT_RECALC_MS = 800;

/**
 * How long a View that reads the MeasureReports waits for an evaluation that is in flight before it
 * runs anyway and answers for itself (owner batch 3, 2026-12-04).
 *
 * The wait exists so a load cannot flash a false `measure_reports_missing` (owner batch 2): the
 * evaluation publishes in ~16 s on the cms125 example, measured. But a wait with no floor is a
 * promise that can never be kept — an evaluation whose request is never answered (a dropped worker
 * message, a dead engine) would leave the View waiting forever, saying "Not run yet." instead of
 * the truth. After this long the run happens regardless: if the reports really are absent the notice
 * says exactly that, and if the evaluation was merely slow it has published by then.
 *
 * ONE deadline per wait (see `reportsWaitSince`): switching the node or editing does NOT restart it,
 * or a user moving around the drawer could postpone the answer for ever.
 */
const REPORTS_WAIT_MS = 60_000;

/** The document as text (the pane's source of truth); a persisted `compose: 1` document is read through the migration. */
function documentTextOf(resource: Record<string, unknown> | null | undefined): string {
  if (!resource) return "";
  const doc = migrateComposeDocument(resource);
  return doc ? serializeComposeDocument(doc) : "";
}

const kindsOf = (doc: ComposeDocument) => doc.nodes.map((n) => (isQueryNode(n) ? ("query" as const) : ("view" as const)));

export function ComposerPane({
  documentId: documentIdentity,
  resetKey,
  entry,
  measureReports,
  dataset = null,
  reportsPending = false,
  resourceTypeCounts = [],
  remoteSession,
  concepts,
  reportsProvenance,
  composeUnavailable,
  onChange,
  recalcMs,
  connected = false,
  onBusy,
  onActiveNodeChange,
  openJsonFor = null,
  onJsonOpened,
  run,
  onRunResult,
  onRunPending,
}: ComposerPaneProps) {
  const pane = useRef<ComposePaneHandle | null>(null);

  // The document as TEXT: the pane is the editor, the entry is the record.
  const [text, setText] = useState(() => documentTextOf(entry.resource));
  /** The text we last committed (or adopted): what the entry says back to us is not a new document. */
  const committed = useRef(text);
  const doc = useMemo(() => {
    // Lenient: a half-typed document keeps the bar and the editor usable (the run refuses it).
    const parsed = (() => {
      try {
        return migrateComposeDocument(JSON.parse(text) as unknown);
      } catch {
        return null;
      }
    })();
    return parsed;
  }, [text]);

  // A document written from OUTSIDE the pane (the drawer adds / renames / removes a node) replaces the text.
  useEffect(() => {
    const next = documentTextOf(entry.resource);
    if (!next || next === committed.current) return;
    committed.current = next;
    setText(next);
  }, [entry.resource]);

  const commitText = useCallback(
    (next: string) => {
      setText(next);
      const parsed = (() => {
        try {
          return migrateComposeDocument(JSON.parse(next) as unknown);
        } catch {
          return null;
        }
      })();
      if (!parsed) return; // not a document yet: it stays on screen, and the run says so
      committed.current = serializeComposeDocument(parsed);
      onChange(parsed);
    },
    [onChange],
  );

  /** Write one node's field through the document (the source selector's commit). */
  const commitDoc = useCallback(
    (mutate: (d: ComposeDocument) => void) => {
      if (!doc) return;
      const next = JSON.parse(JSON.stringify(doc)) as ComposeDocument;
      mutate(next);
      commitText(serializeComposeDocument(next));
    },
    [doc, commitText],
  );

  /**
   * R31, as the owner re-cut it (2026-12-04): a View's READ is one choice out of
   * the tables it could read — the CQL's MeasureReports, or one RESOURCE TYPE of
   * the loaded data — so the resource types live in this dropdown, not in a
   * section of the drawer (`lib/readsChoice.ts` owns the rule: `source` says
   * which TABLE, the ViewDefinition's `resource` says which TYPE).
   *
   * Owner batch 2 (2026-12-04): MeasureReport is ONE choice, not two. How many
   * MeasureReport resources the DATASET itself holds decides the fallback, and the
   * choice's own label says which source it will use (`lib/readsChoice.ts`
   * `measureReportReadTarget` is the precedence, in one place).
   */
  const readsAvailability = useMemo(
    () => ({
      reportsCount: measureReports ? measureReports.length : null,
      datasetCount: resourceTypeCounts.find((t) => t.type === MEASURE_REPORT_TYPE)?.count ?? 0,
    }),
    [measureReports, resourceTypeCounts],
  );
  const setRead = (label: string, value: string) =>
    commitDoc((d) => {
      const node = d.nodes.find((n) => n.label === label);
      const target = readTargetOf(value, readsAvailability);
      if (!node || !isViewNode(node) || !target) return;
      node.source = target.source;
      node.viewDefinition.resource = target.resource;
    });

  // The node the pane shows (the drawer's open row) and the node a run targets (the pane reports it).
  const activeLabel = doc ? composeActiveLabel(doc, entry.activeNode) : null;
  const [target, setTarget] = useState<NodeTarget | null>(null);
  const targetRef = useRef<NodeTarget | null>(null);
  const onTargetChange = useCallback((next: NodeTarget) => {
    targetRef.current = next;
    setTarget((prev) => (prev && prev.index === next.index ? prev : next));
  }, []);
  const activeIndex = target?.index ?? -1;

  const activeNodeLabel = useActiveNodeLabel(entry, doc, target);
  /**
   * RV-T4C-05 / RV-R31-12: the shared 0-row hint names the resource the View on screen
   * reads — the SAME decision the Cleanroom's console makes for the View whose rows it
   * shows (`lib/canvas.ts:viewResourceOfNode`, one rule). A Query reads whatever its
   * dependencies read — several types — so it passes none.
   */
  const vdResource = useMemo(() => viewResourceOfNode(doc, activeNodeLabel), [doc, activeNodeLabel]);
  /**
   * The node a pending run targets — what the results area names while nothing has landed yet
   * (`Running Query person…`; owner, 2026-12-04). It is derived from the document and the target the
   * pane reports, never from a timer, and it is reported UP with `onRunPending` so the console (which
   * owns the results in this app) names the same node.
   */
  const pendingNode = useMemo<NodeRef | null>(() => {
    if (!doc || doc.nodes.length === 0) return null;
    const at = activeIndex >= 0 && activeIndex < doc.nodes.length ? activeIndex : doc.nodes.length - 1;
    const node = doc.nodes[at];
    if (!node) return null;
    return { kind: isQueryNode(node) ? "query" : "view", label: node.label };
  }, [doc, activeIndex]);

  // The envelope is the APP's (the console shows it); a run in progress is this pane's.
  const latestRun = useRef(run);
  latestRun.current = run;
  /** idle → scheduled (a run is behind the debounce) → running → idle. */
  const [phase, setPhase] = useState<"idle" | "scheduled" | "running">("idle");
  /**
   * What the run in flight is doing with a size right now — a declared remote file's transfer
   * (`Downloading omop_concept_map · 12.3 of 27.0 MB`; owner, 2026-12-05). The worker reports it on the
   * request's own id while it runs; the pending results area shows it beside the spinner, and it is
   * cleared the moment the transfer ends (success or failure) so no stale byte count outlives it.
   */
  const [progress, setProgress] = useState<string | null>(null);
  const busy = useRef(false);
  /** A change that arrived while a run was in flight: one more run follows, never a dropped edit. */
  const pending = useRef(false);
  /** When THIS wait for the MeasureReports began (null: not waiting). The deadline is measured from here. */
  const reportsWaitSince = useRef<number | null>(null);
  /** The report wait has run out (see `REPORTS_WAIT_MS`): the node runs and answers for itself. */
  const [reportsWaitExpired, setReportsWaitExpired] = useState(false);

  const unavailable = composeUnavailable ?? (connected ? "Views and Queries run in the browser. They are not available while the Cleanroom is connected to a server." : null);
  const canRun = doc !== null && doc.nodes.length > 0 && unavailable === null;
  const delay = recalcMs > 0 ? recalcMs : DEFAULT_RECALC_MS;
  const measureReportsJson = useMemo(() => JSON.stringify(measureReports ?? []), [measureReports]);
  // A dataset change re-runs the open node, exactly as a reports change does: its rows are the answer.
  const datasetJson = useMemo(() => JSON.stringify(dataset?.resources ?? []), [dataset]);
  const docJson = useMemo(() => (doc ? JSON.stringify(doc) : ""), [doc]);

  const runRef = useRef<() => Promise<void>>(async () => undefined);
  runRef.current = runNow;

  /**
   * The node a run would target reads its rows from the CQL's MeasureReports — the one source the
   * session cannot have before its evaluation has run. `readValueOf` is the same rule the Reads
   * control obeys (one concept, one place), so the gate cannot drift from what the View reads.
   */
  const targetReadsMeasureReports = useMemo(() => {
    if (!doc) return false;
    const at = activeIndex >= 0 ? activeIndex : doc.nodes.length - 1;
    const node = doc.nodes[at];
    return !!node && isViewNode(node) && readValueOf(node) === MEASURE_REPORT_READ;
  }, [doc, activeIndex]);

  useEffect(() => {
    if (!canRun) {
      // Nothing to run: no run is pending, so the console is the CQL evaluation's again.
      onRunPending?.(false, null);
      return;
    }
    // The false error, removed at its root (owner batch 2, 2026-12-04): a View over the MeasureReports
    // was scheduled (and queued behind the CQL evaluation) before the evaluation could publish them,
    // so every example load flashed `measure_reports_missing` and then ran again with the rows. The
    // report-readiness signal is the App's (`reportsPending`); when it clears this effect re-fires and
    // the ONE run that happens is against the real reports — or against none, when the evaluation
    // produced none, and then the error it shows is true.
    //
    // Owner batch 3 (2026-12-04): the SAME window is what the console must not fill with the CQL
    // evaluation's rows — a node run is queued (below) or waiting for those reports (the branch
    // above), so the App is told either way and shows this node, not the evaluation, until it lands.
    if (reportsPending && targetReadsMeasureReports && !reportsWaitExpired) {
      onRunPending?.(true, pendingNode);
      // The wait has a floor, measured from when the wait began — a re-render (a node switch, an
      // edit) reschedules only the REMAINING time, it does not hand out a fresh minute.
      if (reportsWaitSince.current === null) reportsWaitSince.current = Date.now();
      const remaining = REPORTS_WAIT_MS - (Date.now() - reportsWaitSince.current);
      const t = setTimeout(() => setReportsWaitExpired(true), Math.max(0, remaining));
      return () => clearTimeout(t);
    }
    // Not waiting any more (the reports arrived): the next wait starts from zero.
    if (!reportsPending) reportsWaitSince.current = null;
    if (!reportsPending && reportsWaitExpired) setReportsWaitExpired(false);
    setPhase("scheduled");
    onRunPending?.(true, pendingNode);
    const t = setTimeout(() => void runRef.current(), delay);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
    // `stale` is a dependency in its own right: when the data outgrows the reports, the node re-runs and the warning shows.
  }, [docJson, measureReportsJson, datasetJson, reportsProvenance, reportsProvenance?.stale, canRun, activeIndex, delay, reportsPending, targetReadsMeasureReports, reportsWaitExpired]);

  // A pane that goes away (its tab closed) leaves no run behind to wait for.
  useEffect(() => () => onRunPending?.(false, null), []); // eslint-disable-line react-hooks/exhaustive-deps

  /**
   * The transfer's own progress belongs to the PENDING run, so it travels up the channel that already
   * reports the pending run (`onRunPending`) rather than a second one: the node is unchanged, only what it
   * is doing moved. Nothing fires while the pane is idle, so a settled run never carries a byte count.
   */
  useEffect(() => {
    if (phase === "idle") return;
    onRunPending?.(true, pendingNode, progress);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase, pendingNode, progress]);

  async function runNow(): Promise<void> {
    if (!doc || unavailable !== null) {
      // Nothing will run: no run is pending.
      onRunPending?.(false, null);
      return;
    }
    const index = targetRef.current?.index ?? doc.nodes.length - 1;
    const node = doc.nodes[index];
    if (!node) {
      onRunPending?.(false, null);
      return;
    }
    if (busy.current) {
      // Served in order: this request runs when the one in flight has landed.
      pending.current = true;
      return;
    }
    busy.current = true;
    onBusy?.(true);
    setPhase("running");
    const nodeRef: NodeRef = { kind: isQueryNode(node) ? "query" : "view", label: node.label };
    const started = performance.now();
    let env: ComposeSqlQueryResult;
    try {
      // ONE transport (lib/composeRun.ts): the source rule, the MeasureReports checks and a
      // thrown request all come back as this run's envelope — never a silent empty result.
      env = await runComposerNode(
        doc,
        { kind: "node", index },
        { measureReports, reportsProvenance, dataset, remoteSession, concepts },
        // The run's own progress rides the request (one transport, one id): the transfer says what it is
        // doing while it does it, and the answer still arrives exactly once.
        (msg) => workerRequest(msg, (p) => setProgress(p.text)),
        entry.id,
      );
    } catch (e) {
      // The transport answers failures; anything that still escapes is reported as THIS run's, by name.
      env = thrownRun(null, composeTargetOfNode(node), node.label, e instanceof Error ? e.message : String(e)) as unknown as ComposeSqlQueryResult;
    }
    const elapsedMs = performance.now() - started;
    // A very large result is capped, and the cap is one warning in the notice above the table.
    if ((env.rows ?? []).length > NODE_ROW_CAP) {
      env = {
        ...env,
        rows: (env.rows ?? []).slice(0, NODE_ROW_CAP),
        diagnostics: [
          ...(env.diagnostics ?? []),
          { code: "rows_truncated", severity: "warning", message: `Showing the first ${NODE_ROW_CAP} rows; the result is larger.` },
        ],
      };
    }
    // A failed run never yields an empty table: the last good rows stay, named by the footer.
    const executed = env.steps?.execute.status === "ok";
    const rowCount = (env.rows ?? []).length;
    const prev = latestRun.current;
    onRunResult({
      seq: prev.seq + 1,
      running: false,
      ranAt: Date.now(),
      columns: executed ? (env.columns ?? []) : prev.columns,
      rows: executed ? (env.rows ?? []) : prev.rows,
      sql: env.ok ? (env.sql ?? null) : prev.sql,
      diagnostics: env.diagnostics ?? [],
      // The whole envelope IS the run's steps (schema · ok · stop_after · three steps):
      // `HowItRan` reads it as one object, the same shape the viewing room hands over.
      steps: env,
      viewKinds: kindsOf(doc),
      rowsFrom: executed ? { ...nodeRef, rowCount } : prev.rowsFrom,
      status: env.ok ? { node: nodeRef, ok: true, rowCount, elapsedMs } : { node: nodeRef, ok: false, elapsedMs },
    });
    setProgress(null);
    busy.current = false;
    onBusy?.(false);
    if (pending.current) {
      // An edit arrived while this run was in flight: one more run follows, so a run is STILL
      // pending and the console keeps showing this node.
      pending.current = false;
      setPhase("scheduled");
      setTimeout(() => void runRef.current(), 0);
    } else {
      setPhase("idle");
      // The result has landed: the console may go back to whichever ran last.
      onRunPending?.(false, null);
    }
  }

  // Ctrl/Cmd+Enter runs the node now and lands on the table (the pane's hint promises it; an
  // error is the notice block there). The CQL console keeps its own keys: an event inside it is
  // never ours.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.key !== "Enter") return;
      const target = e.target as Element | null;
      if (target?.closest?.('[data-testid="results-console"]')) return;
      if (unavailable !== null || !canRun) return;
      e.preventDefault();
      void runRef.current();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [canRun, unavailable]);

  // "Add Query from Library…" (the drawer's + menu) asks for the new node's JSON view: serve it once.
  useEffect(() => {
    if (!openJsonFor || openJsonFor !== activeNodeLabel) return;
    pane.current?.openJson();
    onJsonOpened?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openJsonFor, activeNodeLabel]);

  const editorState = useCallback((state: ComposeEditorState) => {
    // The app's test/focus hooks (the shared pane publishes its editors the same way in both apps):
    // `editors` is keyed `node:<index>` / `node:<index>:json`, `activeEditor` is the visible one.
    const w = window as unknown as Record<string, unknown>;
    w.__crComposeEditors = state.editors;
    w.__crComposeActiveEditor = state.activeEditor;
    w.__crComposeSetDocument = state.setDocument;
    w.__crComposeDocument = state.getDocument;
  }, []);

  /**
   * The run as the pane renders it: `running` covers "scheduled or in flight" (the debounce counts),
   * and `runningNode` names what that pending run targets — the results area says `Running Query
   * person…` instead of "Not run yet." for the whole wait (owner, 2026-12-04: the slow OMOP nodes
   * sit there for 15–35 s).
   */
  const envelope = useMemo<RunEnvelope>(
    () => ({
      ...run,
      running: phase !== "idle",
      runningNode: phase !== "idle" ? pendingNode : null,
      progress: phase !== "idle" ? progress : null,
    }),
    [run, phase, pendingNode, progress],
  );

  return (
    <section className="pane view-pane sqlquery-pane" data-testid="sqlquery-pane" data-composition={entry.id}>
      <div className="sqlquery-composer">
        <ComposePane
          ref={pane}
          resetKey={resetKey ?? entry.id}
          documentId={documentIdentity ?? entry.id}
          text={text}
          onChange={commitText}
          activeLabel={activeLabel}
          onActiveLabelChange={(label) => {
            if (label) onActiveNodeChange?.(label);
          }}
          onTargetChange={onTargetChange}
          run={envelope}
          outputTab="table"
          onOutputTabChange={() => undefined}
          // R30: the console is the only place results appear in this app.
          showOutput={false}
          unavailable={unavailable}
          vdResource={vdResource}
          nodeBarExtra={(node) => {
            if (!isViewNode(node)) return null;
            const ownType = typeof node.viewDefinition.resource === "string" ? node.viewDefinition.resource : null;
            // ONE MeasureReport choice (owner batch 2): `readsChoices` merges the dataset's own
            // MeasureReport resources into the CQL reports row and says which source it will use.
            const rows = readsChoices(resourceTypeCounts, ownType, readsAvailability);
            const value = readValueOf(node);
            return (
              <label>
                Reads{" "}
                <select
                  value={value}
                  onChange={(e) => setRead(node.label, e.target.value)}
                  aria-label="Which table and resource type this View reads"
                  title="What this View reads: the CQL evaluation's MeasureReport, or one resource type of the loaded data. MeasureReport reads the CQL output when the session has it, and the dataset's own MeasureReport resources only when it does not. The View's columns are its own — pick a type whose paths they have."
                  data-testid="sqlquery-view-source"
                  disabled={unavailable !== null}
                >
                  {value === "" ? (
                    <option value="" disabled>
                      choose what this View reads
                    </option>
                  ) : null}
                  {rows.map((row) => (
                    <option
                      key={row.value}
                      value={row.value}
                      title={row.title}
                      data-testid={`sqlquery-view-source-${row.type ?? "measure-report"}`}
                    >
                      {row.label}
                    </option>
                  ))}
                </select>
              </label>
            );
          }}
          editorState={editorState}
        />
      </div>
    </section>
  );
}

/** The label of the node the pane shows (its own state wins: a rename commits before the entry round-trips). */
function useActiveNodeLabel(entry: ComposerPaneProps["entry"], doc: ComposeDocument | null, target: NodeTarget | null): string | null {
  return useMemo(() => {
    if (!doc) return null;
    const stored = composeActiveLabel(doc, entry.activeNode);
    const at = target?.index ?? -1;
    return doc.nodes[at]?.label ?? stored;
  }, [doc, entry.activeNode, target]);
}
