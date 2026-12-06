import { useEffect, useRef, useState } from "react";
import { workerRequest } from "./BootOverlay";
import { PaginatedTable } from "./PaginatedTable";
import { Spinner } from "./Spinner";
import { DiagnosticsRow } from "./EditorPane";
import { EvidencePopover } from "./EvidencePopover";
import { AstTree } from "./AstPane";
import { cellDiffClass, diffSummary } from "../lib/runDiff";
import { renderValue } from "../lib/formatValue";
import { useRunDiff } from "./MeasureReportOutput";
import type { CompareResult } from "../lib/verifyCompare";
import type {
  Diagnostics,
  LibraryText,
  DatasetSpec,
  EvaluateResult,
  EvidenceResult,
} from "../lib/protocol";
import { extractCqlSymbols } from "../lib/cqlSymbols";
import type { Artifact } from "../lib/runDiff";
import type { RunEntry } from "../state/workspace";
import { formatRunTimestamp } from "../lib/runHistory";
import { ComposeNotice, HowItRan, ResultsTable, SqlView, type RunEnvelope } from "@fhir4ds/compose-ui";
import { authoredSqlOf, sqlDocumentForms, sqlForms, type SqlForms } from "../../../shared/compose/sqlForms";
import { remoteSourceLine } from "../../../shared/compose/composeReport";
import type { RemoteSourceReport } from "../../../shared/compose/composeSteps";
import { pendingOf, staleSqlSentence } from "../../../shared/compose/composeStatus";

/**
 * REORG phase 6b — the console, now the single home for run OUTPUT.
 * Its sub-tab set is keyed on the ACTIVE editor tab's kind:
 *   library (or kinds without output) → Results / SQL / AST / CQL / Diags
 *   measure → Measure Report (pivot) + Funnel (attrition Sankey)
 *   a View or a Query runs on the composer canvas and lands here like a CQL run (R30)
 * REORG 6g — the console is RUN-CENTRIC: every tab renders from the
 * selected run's replay payload (the run switcher sits right of the
 * tabs). Runs are triggered from the LIBRARY EDITOR (Run button /
 * Ctrl+Enter); the console only displays. The console docks bottom
 * (col1, under the editor) or right (col2).
 *
 * A failing evaluation AUTO-SWITCHES the console to Diagnostics (and
 * back to Results once a run succeeds again) in library contexts.
 *
 * R30 (0.0.28): the console is the ONE place results appear. A View or Query
 * run (the shared composer pane, which renders its editor alone in this app)
 * lands in the SAME Results tab, through the SAME components the viewing room
 * uses — `ComposeNotice` above the table, `ResultsTable`, the composer's status
 * line — and the SQL tab carries the statement AND the run's three steps
 * ("How this ran"), exactly as the viewing room's SQL tab does (2026-12-04
 * review: the separate "How this ran" tab is gone). The tabs show whichever ran
 * LAST (a CQL evaluation or a View/Query), and each tab says which it is showing.
 */

export type ConsoleTab =
  | "results"
  | "defines"
  | "sql"
  | "ast"
  | "cql"
  | "mr"
  | "funnel"
  | "view"
  | "compare";
export type ConsoleContext = "library" | "measure" | "view" | "tests";
export type ConsolePlacement = "bottom" | "right";

/**
 * The workspace's declared remote files, as the OPEN loaded them (owner batch 9, 2026-12-05). `progress` is
 * the transfer's own line while it happens; `sources` are the loaded files (each line names the file, its
 * release, its size, where the bytes came from and what the load cost); `error` is a load that failed, with
 * the file named. Absent state (`EMPTY_SOURCE_PREFETCH`) renders nothing at all.
 */
export interface SourcePrefetchState {
  progress: string | null;
  sources: RemoteSourceReport[];
  error: string | null;
  done: boolean;
}

/** Nothing declared, nothing loading, nothing to say. */
export const EMPTY_SOURCE_PREFETCH: SourcePrefetchState = { progress: null, sources: [], error: null, done: false };

/**
 * R30: the SQL that produced a node run's rows — the statements Generate produced
 * (one `CREATE OR REPLACE VIEW` per View, in plan order), then the statement Execute
 * ran. Both come from the run's own envelope; nothing is re-derived here.
 *
 * Owner batch 9 (2026-12-05): what the tab shows is what RAN. A declared remote file is read through a
 * session table, so the authored `read_parquet('<url>')` is not the statement the engine saw; the run's
 * envelope carries both forms (`executed_sql` per view, `authored_sql` for the whole document). The shape of
 * the document and the choice between the two forms are `shared/compose/sqlForms.ts` (pure, unit-tested);
 * `nodeRunSqlForms` only supplies the run's own fields.
 */
export function nodeRunSqlForms(run: RunEnvelope | null): SqlForms {
  if (!run) return sqlForms(null, null);
  const views = run.steps?.steps.generate.views ?? [];
  const executed = run.sql ?? null;
  return sqlDocumentForms(views, executed, authoredSqlOf(run.steps ?? null, executed));
}

/** The statement this run EXECUTED (default view of the SQL tab). */
export function nodeRunSql(run: RunEnvelope | null): string | null {
  return nodeRunSqlForms(run).executed;
}

const CONTEXT_TABS: Record<ConsoleContext, Array<{ id: ConsoleTab; label: string }>> = {
  // S26 (items 1+2): the Defines tab is REMOVED from both surfaces —
  // the library console's Results tab already shows EVERY define's
  // output (S23-1 all-defines doctrine); the measure surface is
  // MeasureReport + Funnel only.
  // R30: one set of tabs for a CQL evaluation AND for a View or Query run —
  // the run's three steps ("How this ran") are under the SQL tab, exactly as in the
  // viewing room (the owner's 2026-12-04 review: no separate tab for them).
  library: [
    { id: "results", label: "Results" },
    { id: "sql", label: "SQL" },
    { id: "cql", label: "CQL" },
    { id: "ast", label: "AST" },
  ],
  measure: [
    { id: "mr", label: "Measure Report" },
    { id: "funnel", label: "Funnel" },
  ],
  // S31/R30: a View or a Query runs on the composer's canvas, and its rows are
  // the console's Results — the same four tabs, whichever ran last.
  view: [
    { id: "results", label: "Results" },
    { id: "sql", label: "SQL" },
    { id: "cql", label: "CQL" },
    { id: "ast", label: "AST" },
  ],
  // 6h: the Expected Results editor's console context — authored
  // expectations derived against the latest library run (#62).
  tests: [{ id: "compare", label: "Results" }],
};

export function ResultsConsole({
  connected,
  evaluating,
  libraries,
  main,
  dataset,
  parameters,
  outputColumns,
  selection,
  result,
  baselineArtifact,
  context,
  mrOutput,
  funnelOutput,
  verifyCompare,
  compareStale,
  runRequest,
  runs,
  displayRun,
  onSelectRun,
  onManualRun,
  activeTab,
  onTabChange,
  nodeRun = null,
  lastRunKind = "cql",
  vdResource = null,
  emptyReason = null,
  sourcePrefetch = EMPTY_SOURCE_PREFETCH,
}: {
  /** S33: true while an evaluation is executing — the Results empty state
   *  shows a spinner instead of the static hint. */
  evaluating?: boolean;
  /**
   * The workspace's declared remote files, as the OPEN loaded them (owner batch 9, 2026-12-05). Rendered
   * above the results: the transfer's line while it happens, then one line per loaded file naming it, its
   * release, its size, where the bytes came from and what the load cost. Absent state renders nothing.
   */
  sourcePrefetch?: SourcePrefetchState;
  libraries: LibraryText[];
  main: LibraryText;
  dataset: DatasetSpec | null;
  /** S16 item 4: connected mode explains via /api/explain (server rows). */
  connected?: boolean;
  parameters: Record<string, unknown>;
  outputColumns: Record<string, string> | null;
  /** 6g: settings recalc delay — also debounces the Defines matrix. */
  /** Current editor selection text (null/empty disables Run-Selection). */
  selection: string | null;
  /** Live auto-evaluation of the entrypoint library (app heartbeat). */
  result: EvaluateResult | null;
  baselineArtifact: Artifact | null;
  /** Active editor kind — decides which sub-tabs exist. */
  context: ConsoleContext;
  /** Measure Report pivot node (measure context). */
  mrOutput: React.ReactNode;
  /** REORG 6e: attrition-funnel node (measure context). */
  funnelOutput: React.ReactNode;
  /** 6h #62: derived expected-vs-actual compare (tests context). */
  verifyCompare: CompareResult | null;
  /** True when the latest library run failed — nothing to compare. */
  compareStale: boolean;
  /** REORG 6e: Ctrl/Cmd+Enter from the editor lands here (nonce bumps). */
  runRequest: { mode: "library" | "selection"; nonce: number } | null;
  /** REORG 6g: the run ring (last 20) + which entry the tabs render. */
  runs: RunEntry[];
  displayRun: RunEntry | null;
  onSelectRun: (id: string | null) => void;
  /** Manual runs (Run button / Ctrl+Enter) land in App's ring. */
  onManualRun: (p: {
    mode: "library" | "selection";
    origin?: "server" | "browser";
    library: string;
    cql: string;
    ok: boolean;
    sql?: string;
    rows?: Array<Record<string, unknown>>;
    columns?: string[];
    column_types?: Record<string, string>;
    ms?: number | null;
    diags?: Diagnostics[];
  }) => void;
  activeTab: ConsoleTab;
  onTabChange: (t: ConsoleTab) => void;
  /** R30: the last View/Query run (the composer's envelope, held by the App). */
  nodeRun?: RunEnvelope | null;
  /** R30: which kind of run the Results/SQL/How tabs show — whichever ran LAST. */
  lastRunKind?: "cql" | "node";
  /**
   * RV-R31-12: the resource type the View on screen reads, for the shared 0-row
   * hint (the same value the composer pane uses — `lib/canvas.ts:viewResourceOfNode`).
   * Null for a Query, which reads whatever its dependencies read.
   */
  vdResource?: string | null;
  /**
   * Why a zero-row answer is empty, derived by the App from the loaded dataset's resource-type counts and
   * the resource types this node reads (`lib/emptyResult.ts`). Null when there is nothing to explain.
   */
  emptyReason?: string | null;
}) {
  const [error, setError] = useState<string | null>(null);
  const seqRef = useRef(0);

  // Errors are not a tab: every failed run carries its diagnostics in
  // the run payload, and the Results panel renders them inline — the
  // failure stays next to the output it replaced (no tab switching).

  // A context switch can strand the persisted tab (e.g. "sql" while a
  // view editor is active) — clamp to the context's first tab.
  const tabs = CONTEXT_TABS[context];
  useEffect(() => {
    if (!tabs.some((t) => t.id === activeTab)) {
      onTabChange(tabs[0].id);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [context, activeTab]);

  // Ctrl/Cmd+Enter in the editor: (re)run via the request nonce.
  const runRef = useRef<typeof run>(null!);
  useEffect(() => {
    if (runRequest) void runRef.current(runRequest.mode);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runRequest?.nonce]);
  const run = async (mode: "library" | "selection") => {
    const seq = ++seqRef.current;
    setError(null);
    try {
      const resp = await workerRequest(
        mode === "selection"
          ? {
              type: "evaluate_snippet",
              libraries,
              main,
              snippet: selection ?? "",
              dataset,
              parameters,
            }
          : {
              type: "evaluate_library",
              libraries,
              main,
              dataset,
              parameters,
              emit_sql: true,
            },
      );
      if (seq !== seqRef.current) return;
      const env = JSON.parse((resp as { envelope: string }).envelope) as {
        ok: boolean;
        cql?: string;
        sql?: string;
        diagnostics?: Diagnostics[];
        columns?: string[];
        column_types?: Record<string, string>;
        rows?: Array<Record<string, unknown>>;
        timing_ms?: Record<string, number>;
      };
      // REORG 6g: the response becomes a RING ENTRY — the switcher can
      // replay its table, SQL, AST and executed CQL later. App owns the
      // history write; the new entry overrides the displayed result.
      onManualRun({
        mode,
        origin: 'browser',  // this run path IS the worker
        library: main.name,
        cql: env.cql ?? main.text,
        ok: !!env.ok,
        sql: env.ok ? env.sql : undefined,
        rows: env.rows,
        columns: env.columns,
        column_types: env.column_types,
        ms: env.timing_ms?.evaluate ?? null,
        diags: env.ok ? undefined : env.diagnostics ?? [],
      });
    } catch (e) {
      if (seq === seqRef.current) {
        setError(e instanceof Error ? e.message : String(e));
      }
    }
  };
  runRef.current = run;

  // Cell-level evidence drill-in for the live results table.
  // S18: latest displayRun for call-time reads inside async explain.
  const displayRunRef = useRef(displayRun);
  displayRunRef.current = displayRun;
  const [cellEvidence, setCellEvidence] = useState<{
    patientId: string;
    population: string;
    evidence: EvidenceResult | null;
  } | null>(null);

  const explainCell = async (patientId: string, population: string) => {
    setCellEvidence({ patientId, population, evidence: null });
    // S18: displayRun payload is read at CALL time (defined below at
    // render; closure captures the latest via function ref).
    const runPayload = displayRunRef.current?.payload as
      | { origin?: string; library?: string; cql?: string }
      | null
      | undefined;
    // S20: evidence evaluates the DISPLAYED RUN's library — the payload
    // carries the executed cql + library name. Current-editor props are
    // IGNORED for the main library (they may have drifted post-run or
    // belong to a different tab); other workspace libs ride along so
    // includes resolve. output_columns derive from the RUN text only —
    // never another library's measure/expected mapping.
    const explainMainName = runPayload?.library ?? main.name;
    const explainMainText = runPayload?.cql ?? main.text;
    const explainLibraries = [
      { name: explainMainName, text: explainMainText },
      ...libraries.filter((l) => l.name !== explainMainName),
    ];
    const runDeclared = new Set(
      extractCqlSymbols(explainMainText).defines.map((d) => d.name),
    );
    // S26a (item 6): evidence explains the CLICKED column's own define.
    // The clicked column name IS a define of the run's library (cells
    // carry data-testid cell-<pid>-<column>) — narrow BOTH paths to it:
    // the worker path (no measure-shaped output_columns leaking another
    // population's mapping) and the server path (output_columns on
    // /api/explain, same narrowing seam as _route_evaluate). Only fall
    // back to the measure-mapped/run columns when the clicked name is
    // not a declared define (aliased output columns).
    const clickedIsDefine = runDeclared.has(population);
    const explainColumns: Record<string, string> | null = clickedIsDefine
      ? { [population]: population }
      : outputColumns && Object.keys(
          Object.fromEntries(
            Object.entries(outputColumns).filter(([, define]) =>
              runDeclared.has(define),
            ),
          ),
        ).length
        ? Object.fromEntries(
            Object.entries(outputColumns).filter(([, define]) =>
              runDeclared.has(define),
            ),
          )
        : null;
    try {
      // S18 fix: explain follows the RUN'S ORIGIN, not the connection
      // state — a browser-origin run (default dataset p1/p2 rows) must
      // explain through the worker even while connected; a server-origin
      // run uses /api/explain (which merges workspace parameter defaults).
      let env: EvidenceResult;
      const runOrigin = runPayload?.origin;
      if (connected && runOrigin === "server") {
        const res = await fetch("/api/explain", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            libraries: explainLibraries,
            library: explainMainName,
            patient_id: patientId,
            parameters,
            ...(explainColumns ? { output_columns: explainColumns } : {}),
          }),
        });
        env = (await res.json()) as EvidenceResult;
      } else {
        const resp = await workerRequest({
          type: "explain_patient",
          libraries: explainLibraries,
          main: { name: explainMainName, text: explainMainText },
          dataset,
          patient_id: patientId,
          parameters,
          output_columns: explainColumns,
        });
        env = JSON.parse(resp.envelope);
      }
      setCellEvidence((cur) =>
        cur && cur.patientId === patientId && cur.population === population
          ? { patientId, population, evidence: env }
          : cur,
      );
    } catch (e) {
      setCellEvidence({
        patientId,
        population,
        evidence: {
          schema: 1,
          ok: false,
          diagnostics: [
            {
              code: "evaluation_error" as const,
              severity: "error" as const,
              message: e instanceof Error ? e.message : String(e),
            },
          ],
          patient_id: patientId,
          populations: {},
          definitions: [],
        },
      });
    }
  };

  // Diff chips + per-cell diff classes describe the LATEST run; a
  // pinned historical run renders plain (its diff window has moved on).
  const latestRun = runs[runs.length - 1] ?? null;
  const isLatest = displayRun != null && displayRun.id === latestRun?.id;
  const payload = displayRun?.payload ?? null;
  const payloadRows = payload?.rows;
  const payloadColumns = payload?.columns;
  const runDiff = useRunDiff(result, baselineArtifact);
  const dsum = diffSummary(runDiff);
  /** R30: the Results/SQL/How tabs show the run that ran LAST — a CQL evaluation or a View/Query run. */
  const showingNode = lastRunKind === "node";
  /**
   * RV-R31-01: did the run on screen actually EXECUTE? A failed run keeps the
   * last successful run's rows AND its SQL (so the failure never blanks the
   * audit trail), but the SQL tab must then say whose statement it is instead
   * of putting this run's heading over the previous run's statement.
   */
  const nodeExecuted = nodeRun?.steps?.steps?.execute.status === "ok";
  /**
   * Owner, 2026-12-04: while a run is in flight the results area names it — unless the result on screen
   * IS that node's (a re-run keeps the settled line and its rows; `data-running` says a run is going).
   */
  const nodePending = pendingOf({
    running: nodeRun?.running ?? false,
    runningNode: nodeRun?.runningNode ?? null,
    status: nodeRun?.status ?? null,
    rowsFrom: nodeRun?.rowsFrom ?? null,
  });

  return (
    <section className="pane results-console" data-testid="results-console">
      <div className="tab-strip console-subtabs" data-testid="console-subtabs">
        {tabs.map((t) => (
          <button
            key={t.id}
            className={`tab ${activeTab === t.id ? "active" : ""}`}
            data-testid={`console-tab-${t.id}`}
            onClick={() => onTabChange(t.id)}
          >
            {t.label}
          </button>
        ))}
        <div className="console-toolbar-right">
          {!showingNode && isLatest && runDiff && (dsum.changed || dsum.added || dsum.removed) ? (
            <span className="diff-chips" data-testid="diff-chips">
              <span className="diff-chip up" data-testid="diff-chip-changed">
                {dsum.changed} changed
              </span>
              {dsum.added > 0 && (
                <span className="diff-chip add" data-testid="diff-chip-added">
                  {dsum.added} added
                </span>
              )}
              {dsum.removed > 0 && (
                <span
                  className="diff-chip rem"
                  data-testid="diff-chip-removed"
                  title={runDiff.removedPatients.join(", ")}
                >
                  {dsum.removed} removed
                </span>
              )}
            </span>
          ) : null}
          <select
            className="console-run-select"
            data-testid="console-run-select"
            /* RV-R31-08: the ring holds CQL evaluations. While a View or Query run is what the
               console shows, picking one would change nothing visible — the tabs are not its
               output — so the switcher is disabled and says why (its steps are under SQL). */
            disabled={showingNode}
            title={
              showingNode
                ? "These are CQL evaluation runs. The console is showing a View or Query run — its own steps are under SQL."
                : "replay one of the last 20 runs"
            }
            value={isLatest ? "" : (displayRun?.id ?? "")}
            onChange={(e) =>
              onSelectRun(e.target.value === "" ? null : e.target.value)
            }
          >
            <option value="">latest</option>
            {[...runs].reverse().map((r) => (
              <option key={r.id} value={r.id}>
                {formatRunTimestamp(r.createdAt)} · {r.payload?.mode ?? "library"}
                {r.payload?.library ? ` · ${r.payload.library}` : ""}
                {r.payload?.diags?.length ? " · error" : ""}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div
        className="tab-panel"
        hidden={activeTab !== "results"}
        data-testid="console-panel-results"
      >
        {/* Owner batch 9 (2026-12-05): the workspace's declared remote files are loaded when it OPENS, and
            this says so — the transfer's line while it happens (the same element a run's transfer uses),
            then one line per loaded file. A failure names the file instead of vanishing. Nothing renders
            when the workspace declares nothing. */}
        {sourcePrefetch.progress || sourcePrefetch.error || sourcePrefetch.sources.length > 0 ? (
          <div className="console-source-prefetch" data-testid="compose-source-prefetch" data-done={String(sourcePrefetch.done)}>
            {sourcePrefetch.progress ? (
              <div className="console-source-prefetch-transfer" data-testid="compose-source-prefetch-progress">
                <Spinner label="loading the workspace's remote source" />
                <span className="compose-download-progress">{sourcePrefetch.progress}</span>
              </div>
            ) : null}
            {sourcePrefetch.error ? (
              <p className="pane-error" data-testid="compose-source-prefetch-error">
                {sourcePrefetch.error}
              </p>
            ) : null}
            {sourcePrefetch.sources.map((source) => (
              <div
                className="compose-remote-source"
                data-testid="compose-source-prefetch-line"
                data-status={source.status}
                data-origin={source.origin ?? ""}
                data-url={source.url}
                key={source.url}
              >
                {remoteSourceLine(source)}
              </div>
            ))}
          </div>
        ) : null}
        {/* R30: a View or Query run — the shared composer chrome, in the console. */}
        {showingNode ? (
          <div className="console-node-results" data-testid="console-node-results">
            <ComposeNotice diagnostics={nodeRun?.diagnostics ?? []} node={nodeRun?.status?.node ?? null} />
            <ResultsTable
              columns={nodeRun?.columns ?? []}
              rows={nodeRun?.rows ?? []}
              ranAt={nodeRun?.ranAt ?? null}
              vdResource={vdResource}
              emptyReason={emptyReason}
              // Owner, 2026-12-04: a run in flight shows a spinner and the node it is running —
              // never "Run the view to see results." / "Not run yet." for the 15–35 s a slow node takes.
              running={nodePending !== null}
              runningNode={nodePending?.node ?? null}
              // A remote file's transfer says what it is doing while it does it (owner, 2026-12-05).
              progress={nodeRun?.progress ?? null}
              /*
               * The run's facts, as this console states them (owner batch 6, 2026-12-05): ONE footer row
               * under the table — the pager and the run's statistics together, the layout this console's
               * own CQL and measure tables use. `compose-status` is the footer's statistics slot, so it
               * keeps its testid, its role and its data attributes (the journeys' run signal) and is no
               * longer a second line below the table. Owner batch 4: while a run whose result is not on
               * screen is pending the line is empty (the spinner is the state) and `data-pending*` say
               * WHICH run that is, so nothing is unlabelled.
               */
              footer={{
                status: nodeRun?.status ?? null,
                rowsFrom: nodeRun?.rowsFrom ?? null,
                pending: nodePending,
                seq: nodeRun?.seq ?? 0,
                runInFlight: nodeRun?.running ?? false,
                progress: nodeRun?.progress ?? null,
              }}
            />
          </div>
        ) : null}
        {showingNode ? null : (
        <>
        {error && <p className="pane-error" data-testid="console-error">{error}</p>}
        {payload?.diags && payload.diags.length > 0 && (
          <div className="diag-list" data-testid="console-diags">
            {payload.diags.map((d, i) => (
              <DiagnosticsRow key={i} diag={d} />
            ))}
          </div>
        )}
        {payloadRows && payloadColumns && payloadColumns.length > 0 && (
          <>
          {/* Owner batch 8 (2026-12-05): a CQL evaluation that answered no patients says so in ONE
              short line, where the table would be — no dashed box, no sentence. The footer below still
              states the run (`0 rows · N columns`), so an empty result looks like a result. */}
          {payloadRows.length === 0 ? (
            <p className="results-empty" data-testid="results-empty">No patients in this evaluation.</p>
          ) : null}
          <PaginatedTable
            testId="results-table"
            rowCount={payloadRows.length}
            stats={
              <>
                {/* Owner batch 9 (2026-12-05): the SQL tab has no provenance header any more, and the one
                    fact its header carried that this footer lacked is WHICH library the statement came from —
                    so it is here, first, where the run's size and time already are. */}
                {main.name ? `${main.name} · ` : ""}
                {payloadRows.length} rows · {payloadColumns.length} columns
                {displayRun
                  ? ` · ${formatRunTimestamp(displayRun.createdAt)}`
                  : ""}
                {payload?.ms != null ? ` · ${Math.round(payload.ms)}ms` : ""}
              </>
            }
            header={
              <tr>
                {payloadColumns.map((c) => (
                  <th key={c}>
                    {c}
                    {payload?.column_types?.[c] && (
                      <span
                        className="type-badge"
                        data-testid={`type-badge-${c}`}
                        title="CQL type"
                      >
                        {payload.column_types[c]}
                      </span>
                    )}
                  </th>
                ))}
              </tr>
            }
            renderRows={({ slice }) =>
              slice(payloadRows).map((row) => {
                const pid = String(row.patient_id ?? "");
                return (
                  <tr key={pid}>
                    {payloadColumns.map((c) => {
                      const isPopulation =
                        c !== "patient_id" && row[c] !== undefined;
                      const dcls =
                        isLatest && isPopulation
                          ? cellDiffClass(runDiff, pid, c)
                          : null;
                      return (
                        <td
                          key={c}
                          className={
                            isPopulation
                              ? `cell-evidence${dcls ? " " + dcls : ""}`
                              : dcls
                                ? dcls
                                : undefined
                          }
                          data-testid={
                            isPopulation ? `cell-${pid}-${c}` : undefined
                          }
                          title={
                            isPopulation
                              ? `why: ${pid} · ${c}${dcls ? " · changed" : ""}`
                              : undefined
                          }
                          onClick={
                            isPopulation
                              ? () => void explainCell(pid, c)
                              : undefined
                          }
                        >
                          {renderValue(row[c])}
                        </td>
                      );
                    })}
                  </tr>
                );
              })
            }
          />
          </>
        )}
        {!payload && evaluating && (
          <div className="pane-hint" data-testid="console-evaluating">
            <Spinner label="evaluating" />
          </div>
        )}
        {!payload && !evaluating && (
          <p className="pane-hint" data-testid="console-empty">
            Run from the editor toolbar (or Ctrl/Cmd+Enter): the whole
            library runs, a selection runs just that expression. The last
            20 runs stay switchable above.
          </p>
        )}
        {cellEvidence && (
          <EvidencePopover
            evidence={cellEvidence.evidence}
            patientId={cellEvidence.patientId}
            population={cellEvidence.population}
            onClose={() => setCellEvidence(null)}
          />
        )}
        </>
        )}
      </div>

      {/* S26 (items 1+2): the Defines tab-panel is REMOVED with its tab —
          the Results tab renders every define's output. */}

      <div
        className="tab-panel"
        hidden={activeTab !== "sql"}
        data-testid="console-panel-sql"
      >
        {/* Owner batch 9 (2026-12-05): NO provenance header on the SQL tab. It repeated the run's own line
            (`CMS125… · CQL evaluation · 22:05:26`) that the results footer and the run selector above already
            state, in a second header over the statement. The one fact the footer lacked for a CQL evaluation —
            WHICH library the SQL came from — now rides the footer itself (see the CQL results table's
            statistics); a node run's line is in the footer beside the pager. What the header also carried is
            kept, because it is not provenance: `console-sql-stale` says whose statement is below when THIS run
            produced none. */}
        {showingNode ? (
          // R30: the generated CREATE VIEW statements, then the statement that
          // produced the rows. ONE HowItRan lives on its own tab — a second copy
          // would be a second set of the same DOM ids, and the same information twice.
          nodeExecuted ? (
            <SqlView forms={nodeRunSqlForms(nodeRun)} testId="sql-view" />
          ) : nodeRun?.rowsFrom && nodeRun.sql ? (
            // RV-R31-01: THIS run executed nothing, so the statement below is the last
            // successful run's — said, never presented under this run's `③ Executed`.
            <>
              <p className="pane-hint console-sql-stale" data-testid="console-sql-stale">
                {staleSqlSentence(nodeRun.rowsFrom)}
              </p>
              <SqlView forms={nodeRunSqlForms(nodeRun)} testId="sql-view" />
            </>
          ) : (
            <p className="pane-hint" data-testid="console-sql-none">
              {nodePending
                ? `Running ${nodePending.node?.label ?? "this run"}… its SQL appears when the run lands.`
                : "This run produced no SQL — it could not run."}
            </p>
          )
        ) : payload?.sql ? (
          <SqlView forms={sqlForms(payload.sql, null)} testId="sql-viewer" />
        ) : (
          <p className="pane-hint" data-testid="sql-empty">
            Run an evaluation to see its translation SQL.
          </p>
        )}
        {/* R30 + the owner's 2026-12-04 review: the composer's three steps and cache counters are
            INFORMATION under the SQL that produced the rows — the same `HowItRan` the viewing room
            renders under its SQL tab, one implementation, no fifth tab. A CQL evaluation has no
            composer steps, so nothing is added for it. */}
        {showingNode ? (
          <HowItRan
            steps={nodeRun?.steps ?? null}
            runSeq={nodeRun?.seq ?? 0}
            viewKinds={nodeRun?.viewKinds ?? []}
            queryLabel={nodeRun?.status?.node?.kind === "query" ? nodeRun.status.node.label : undefined}
          />
        ) : null}
      </div>

      <div
        className="tab-panel"
        hidden={activeTab !== "ast"}
        data-testid="console-panel-ast"
      >
        {payload?.cql ? (
          <AstTree cqlText={payload.cql} connected={connected} />
        ) : (
          <p className="pane-hint" data-testid="ast-empty">
            Run an evaluation to see its AST.
          </p>
        )}
      </div>

      <div
        className="tab-panel"
        hidden={activeTab !== "cql"}
        data-testid="console-panel-cql"
      >
        {payload?.cql ? (
          <SqlView forms={sqlForms(payload.cql, null)} testId="cql-viewer" />
        ) : (
          <p className="pane-hint" data-testid="cql-empty">
            Run an evaluation to see the exact CQL that executed.
          </p>
        )}
      </div>

      <div
        className="tab-panel"
        hidden={activeTab !== "mr"}
        data-testid="console-panel-mr"
      >
        {context === "measure" ? mrOutput : null}
      </div>

      <div
        className="tab-panel"
        hidden={activeTab !== "funnel"}
        data-testid="console-panel-funnel"
      >
        {context === "measure" ? funnelOutput : null}
      </div>

      <div
        className="tab-panel compare-panel"
        hidden={activeTab !== "compare"}
        data-testid="console-panel-compare"
      >
        {context === "tests" ? (
          <CompareOutput result={verifyCompare} stale={compareStale} />
        ) : null}
      </div>
    </section>
  );
}

/**
 * 6h #62: expected-vs-actual matrix, derived client-side (see
 * lib/verifyCompare.ts) — one row per expected patient, one column per
 * population; mismatches sort first and render red. The N/M passed chip
 * rides the pager row's right end (the `.editor-stat` bottom-right
 * convention) and click-filters to failing rows. Recalcs automatically
 * with every heartbeat run — no button.
 */
function CompareOutput({
  result,
  stale,
}: {
  result: CompareResult | null;
  stale: boolean;
}) {
  const [onlyFailed, setOnlyFailed] = useState(false);
  if (stale) {
    return (
      <p className="pane-hint" data-testid="compare-empty">
        The latest library run failed — fix the diagnostics and the
        compare refreshes automatically.
      </p>
    );
  }
  if (!result || result.rows.length === 0) {
    return (
      <p className="pane-hint" data-testid="compare-empty">
        Author expected values in the Expected Results editor — the
        compare recalculates automatically on every run.
      </p>
    );
  }
  const shown = onlyFailed
    ? result.rows.filter((r) => r.mismatch)
    : result.rows;
  const allPass = result.passed === result.total;
  return (
    <PaginatedTable
      testId="compare-table"
      rowCount={shown.length}
      stats={
        <button
          className={`tests-summary ${allPass ? "pass" : "fail"}`}
          data-testid="tests-summary"
          title="show only failing rows"
          onClick={() => setOnlyFailed((v) => !v)}
        >
          {result.passed}/{result.total} passed
          {onlyFailed ? " · failing only" : ""}
        </button>
      }
      header={
        <tr>
          <th>patient_id</th>
          {result.rows[0]?.cells.map((c) => (
            <th key={c.code}>{c.code}</th>
          ))}
        </tr>
      }
      renderRows={({ slice }) =>
        slice(shown).map((r) => (
          <tr key={r.pid} data-testid={`compare-row-${r.pid}`}>
            <td>
              {r.pid}
              {r.missing && (
                <span className="type-badge" title="no row in the actual run">
                  no data
                </span>
              )}
            </td>
            {r.cells.map((c) => (
              <td
                key={c.code}
                className={c.match ? "compare-cell-match" : "compare-cell-miss"}
                data-testid={`compare-${r.pid}-${c.code}`}
              >
                {c.match
                  ? renderValue(c.expected)
                  : `exp ${renderValue(c.expected)} · got ${c.actual === null ? "—" : renderValue(c.actual)}`}
              </td>
            ))}
          </tr>
        ))
      }
    />
  );
}
