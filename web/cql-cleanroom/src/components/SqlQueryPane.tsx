/**
 * SqlQueryPane — compose several views (ViewDefinitions and SQLViews) in one
 * SQLQuery, in the CQL Cleanroom.
 *
 * A SQLQuery composition is stored in the Views drawer like a ViewDefinition
 * (WorkspaceViewDefEntry with kind "sqlquery"); this pane edits and runs it.
 * Tabs: the SQL body, and each view by the table name it exposes, labelled
 * with the source it reads — the loaded DATASET, or the MEASUREREPORTS the
 * CQL evaluation produced.
 *
 * DOCTRINE (web/cql-cleanroom/AGENTS.md, ViewPane.tsx): Views-drawer
 * ViewDefinitions run over MeasureReports ONLY — unchanged. A SQLQuery
 * composition is a SEPARATE kind in the same drawer: every view STATES its
 * source (`dataset` | `measureReports`), a view over the raw dataset says so
 * on its tab and in its bar, and the pane header states the rule. Nothing in
 * this path is shared with the View pane.
 *
 * MeasureReports (feature plan §5.3): a composition that reads them FAILS
 * when the measure has not been evaluated ("no MeasureReports in this
 * session") — an empty table is never staged as success. When the CQL or the
 * dataset changed since the evaluation, the run succeeds and a banner says
 * the reports are older than the CQL.
 *
 * ONE Run button (feature plan §6.7, Amendment 2): the tab that is active
 * is the node that runs — the SQLQuery, or a view — and the output is THAT
 * node's rows; the run line (`compose-output-target`) always names the node
 * that actually ran. The three steps and the cache counters are detail: they
 * live in the Diagnostics tab ("How this ran", always rendered, hidden by
 * the tab). The document text is the single source of truth (edits persist
 * through `onChange`); the run recomputes after the text, the reports or the
 * active tab's node change (settings recalc delay).
 */

import { useEffect, useMemo, useRef, useState } from "react";
import {
  composeLibraryId,
  composeToBundle,
  isSqlView,
  newComposeSqlView,
  newComposeView,
  resourceForLabel,
  serializeComposeDocument,
  type ComposeDocument,
  type ComposeSource,
  type ComposeView,
} from "../../../shared/compose/composeDocument";
import type { ComposeTarget } from "../../../shared/compose/composeSteps";
import { HOW_IT_RAN_TITLE, howItRan, NOT_RUN_YET, staleRowsCaption, thrownRun, type ViewKind, type ViewKinds } from "../../../shared/compose/composeReport";
import { workerRequest } from "./BootOverlay";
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
  /** Auto-recalc delay in ms (0 = off). */
  recalcMs: number;
  /** True when the Cleanroom runs against a connected server (no in-browser engine). */
  connected?: boolean;
  onBusy?: (busy: boolean) => void;
}

type PartKey = "sql" | `view:${number}`;
type OutputTab = "table" | "sql" | "diagnostics";

const SOURCE_LABELS: Record<ComposeSource, string> = {
  dataset: "Dataset resources",
  measureReports: "MeasureReports (CQL output)",
};

/** The document as far as its SHAPE goes, ignoring validation problems. */
export function parseComposeLeniently(resource: Record<string, unknown> | null): ComposeDocument | null {
  return resource && (resource as { compose?: unknown }).compose === 1 && Array.isArray((resource as { views?: unknown }).views)
    ? (resource as unknown as ComposeDocument)
    : null;
}

/** The node a tab stands for: the SQLQuery, or the view at document index `i`. */
const tabTarget = (key: PartKey): ComposeTarget =>
  key === "sql" ? { kind: "sqlquery" } : { kind: "view", index: Number(key.split(":")[1]) };
const targetLabel = (target: ComposeTarget, views: ComposeView[]) => (target.kind === "sqlquery" ? "SQLQuery" : String(views[target.index]?.label ?? ""));

export function SqlQueryPane({ entry, measureReports, reportsProvenance, composeUnavailable, onChange, recalcMs, connected = false, onBusy }: SqlQueryPaneProps) {
  const doc = useMemo(() => parseComposeLeniently(entry.resource), [entry.resource]);
  const [active, setActive] = useState<PartKey>("sql");
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [jsonErrors, setJsonErrors] = useState<Record<number, string>>({});
  const [outputTab, setOutputTab] = useState<OutputTab>("table");
  const [result, setResult] = useState<ComposeSqlQueryResult | null>(null);
  /** Counts completed runs; lets a reader tell one run's report from the previous run's. */
  const [runSeq, setRunSeq] = useState(0);
  const [error, setError] = useState<string | null>(null);
  /** The kinds of the views of the document AS RUN ("How this ran" names a view by its kind). */
  const [viewKinds, setViewKinds] = useState<ViewKinds>([]);
  /** The node and row count of the last run that produced rows; the table shows them after a later run failed (REV-104). */
  const [rowsFrom, setRowsFrom] = useState<{ label: string; rowCount: number } | null>(null);

  const commit = (mutate: (d: ComposeDocument) => void, resetsDrafts = false) => {
    if (!doc) return;
    const next = JSON.parse(JSON.stringify(doc)) as ComposeDocument;
    mutate(next);
    if (resetsDrafts) setDrafts({});
    onChange(JSON.parse(serializeComposeDocument(next)) as ComposeDocument);
  };

  const views = doc?.views ?? [];

  // The active tab is the node a run targets (owner: "it just follows
  // whichever tab is active"); the re-run an edit triggers uses it too.
  const target = tabTarget(active);
  // Recompute after the document, the reports or the target change (settings
  // recalc delay); never two runs at once.
  const docJson = entry.resource ? JSON.stringify(entry.resource) : "";
  const busyRef = useRef(false);
  const measureReportsJson = useMemo(() => JSON.stringify(measureReports ?? []), [measureReports]);
  // Composition is an in-browser capability; a connected server has no
  // endpoint for it, so the pane says so instead of failing per run.
  const canAutoRun = recalcMs > 0 && doc !== null && !connected && !composeUnavailable;
  useEffect(() => {
    if (!canAutoRun) return;
    const t = setTimeout(() => {
      if (busyRef.current) return;
      void run();
    }, recalcMs);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docJson, measureReportsJson, canAutoRun, recalcMs, target.kind, target.kind === "view" ? target.index : -1]);

  async function run() {
    if (!doc || connected || composeUnavailable) return;
    busyRef.current = true;
    onBusy?.(true);
    setError(null);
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
      // A failed run never yields an empty table: the last good rows stay (plan §6.7 e);
      // the run line says which node could not run.
      setResult((last) => (env.rows || !last?.rows ? env : { ...env, rows: last.rows, columns: last.columns }));
      setViewKinds(doc.views.map((v): ViewKind => (isSqlView(v) ? "sqlView" : "viewDefinition")));
      if (env.rows) setRowsFrom({ label: env.steps.execute.target_label ?? "", rowCount: env.rows.length });
      setOutputTab(env.ok ? "table" : "diagnostics");
      if (!env.ok) {
        setError(env.diagnostics?.map((d) => d.message).join("; ") ?? "composition failed");
      }
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e);
      setError(message);
      // The request itself threw: the last good rows stay, and "How this ran"
      // describes THIS run — the node that could not run, no step of the
      // previous run left standing as "ok" (REV-103).
      setResult((last) => (last ? { ...last, ...thrownRun(last, target, targetLabel(target, views), message) } : last));
    } finally {
      // A thrown request completed too — as a failed run: it counts, so a reader can tell it from the run before.
      setRunSeq((n) => n + 1);
      busyRef.current = false;
      onBusy?.(false);
    }
  }

  const setSql = (next: string) =>
    commit((d) => {
      d.sql = next;
    });

  const setViewJson = (index: number, next: string) => {
    setDrafts((prev) => ({ ...prev, [index]: next }));
    let parsed: unknown;
    try {
      parsed = JSON.parse(next);
    } catch (e) {
      setJsonErrors((prev) => ({ ...prev, [index]: (e as Error).message }));
      return;
    }
    setJsonErrors((prev) => {
      const rest = { ...prev };
      delete rest[index];
      return rest;
    });
    const parsedObj = parsed as Record<string, unknown>;
    commit((d) => {
      const view = d.views[index];
      if (isSqlView(view)) {
        if (parsedObj && typeof parsedObj === "object") {
          if (typeof parsedObj.sql === "string") view.sql = parsedObj.sql;
          if (Array.isArray(parsedObj.dependsOn)) view.dependsOn = parsedObj.dependsOn.filter((x): x is string => typeof x === "string");
        }
      } else {
        view.viewDefinition = parsedObj;
      }
    });
  };

  const patchView = (index: number, patch: Partial<ComposeView>) =>
    commit((d) => {
      Object.assign(d.views[index], patch);
      // The canonical identifies the view; it follows the table name.
      if (patch.label !== undefined) {
        d.views[index].resource = resourceForLabel(d.views[index], patch.label);
      }
    });

  const removeView = (index: number) => {
    commit((d) => {
      d.views.splice(index, 1);
    }, true);
    setActive("sql");
  };

  const addView = (make: (existing: ComposeView[]) => ComposeView) => {
    commit((d) => {
      // In the Cleanroom a ViewDefinition view states its table from the start;
      // the bar's "Reads" selector shows (and can change) that choice.
      const view = make(d.views);
      if (!isSqlView(view) && view.source === undefined) view.source = "dataset";
      d.views.push(view);
    }, true);
    setActive(`view:${views.length}`);
  };

  if (!doc) {
    return (
      <section className="pane view-pane" data-testid="sqlquery-pane">
        <div className="pane-error">This composition is not a valid composition document.</div>
      </section>
    );
  }

  const activeIndex = /^view:(\d+)$/.exec(active);
  const activeViewIndex = activeIndex ? Number(activeIndex[1]) : -1;
  const activeView = activeViewIndex >= 0 ? views[activeViewIndex] : undefined;
  const diagnostics = result?.diagnostics ?? [];
  const errors = diagnostics.filter((d) => d.severity === "error");
  const warnings = diagnostics.filter((d) => d.severity !== "error");
  const generate = result?.steps.generate;
  const ran = result ? howItRan(result, viewKinds) : null;
  // The run line names the node that ACTUALLY ran (from the envelope), never the tab open now.
  const ranStatus = !result ? "not_run" : result.ok ? "ok" : "failed";
  const runLine = !result
    ? NOT_RUN_YET
    : result.ok
      ? `Ran ${result.steps.execute.target_label} · ${result.steps.execute.row_count} rows`
      : `${result.steps.execute.target_label} could not run`;
  const sourceOf = (view: ComposeView): string => (isSqlView(view) ? "SQLView (built on other views)" : SOURCE_LABELS[view.source ?? "dataset"]);

  return (
    <section className="pane view-pane sqlquery-pane" data-testid="sqlquery-pane">
      <header className="pane-header">
        <h2>SQLQuery composition</h2>
        <div className="pane-actions">
          <button type="button" data-testid="sqlquery-add-view" onClick={() => addView(newComposeView)} disabled={!!composeUnavailable} title="Add another ViewDefinition to the composition">
            + View
          </button>
          <button type="button" data-testid="sqlquery-add-sqlview" onClick={() => addView(newComposeSqlView)} disabled={!!composeUnavailable} title="Add an SQLView: a view built on other views of this composition">
            + SQL view
          </button>
          <button
            type="button"
            data-testid="compose-run"
            onClick={() => void run()}
            disabled={connected || !!composeUnavailable}
            title={
              connected
                ? "SQLQuery composition runs in the browser, not on a connected server"
                : "Run the composition for the tab you are on: the SQLQuery, or that view. The steps it took are in Diagnostics."
            }
          >
            Run · {targetLabel(target, views)}
          </button>
          <button
            type="button"
            data-testid="sqlquery-download"
            onClick={() => {
              const url = URL.createObjectURL(new Blob([JSON.stringify(composeToBundle(doc), null, 2)], { type: "application/fhir+json" }));
              const a = document.createElement("a");
              a.href = url;
              a.download = `${composeLibraryId(doc)}.bundle.json`;
              document.body.appendChild(a);
              a.click();
              a.remove();
              URL.revokeObjectURL(url);
            }}
            title="Download as a FHIR Bundle: the SQLQuery Library plus every view"
          >
            Download Bundle
          </button>
        </div>
      </header>
      <p className="sqlquery-doctrine" data-testid="sqlquery-doctrine">
        ViewDefinitions in the Views drawer run over <strong>MeasureReports only</strong>. A SQLQuery composition is a separate kind: every view states what it reads — the
        dataset&apos;s raw resources, or the CQL&apos;s MeasureReports — and says so on its tab.
      </p>
      {composeUnavailable && (
        <div className="pane-error" role="alert" data-testid="sqlquery-unavailable">
          This build cannot compose SQLQueries: {composeUnavailable}. The composition is shown read-only — it never shows an empty table.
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
          SQLQuery composition runs in the browser. It is not available while the Cleanroom is connected to a server.
        </div>
      )}
      <div className="compose-run-bar">
        <div
          className="compose-output-target"
          role="status"
          data-testid="compose-output-target"
          data-run-seq={runSeq}
          data-status={ranStatus}
          data-target={result?.steps.execute.target_label ?? "SQLQuery"}
        >
          {runLine}
        </div>
      </div>
      {generate?.status === "failed" ? (
        <div className="pane-error" role="alert" data-testid="sqlquery-generate-error">
          {generate.failed?.error_type ?? "Error"}: {result?.diagnostics[0]?.message}
        </div>
      ) : null}
      <div className="sqlquery-tabs" role="tablist" aria-label="Composition parts" data-testid="sqlquery-tabs">
        <button
          type="button"
          role="tab"
          id={`sq-${entry.id}-tab-sql`}
          aria-selected={!activeView}
          className={!activeView ? "active" : ""}
          onClick={() => setActive("sql")}
          data-testid="sqlquery-tab-sql"
        >
          SQLQuery
        </button>
        {views.map((view, i) => (
          <button
            type="button"
            role="tab"
            key={i}
            id={`sq-${entry.id}-tab-view-${i}`}
            aria-selected={i === activeViewIndex}
            className={i === activeViewIndex ? "active" : ""}
            onClick={() => setActive(`view:${i}`)}
            data-testid={`sqlquery-tab-view-${view.label}`}
            data-source={isSqlView(view) ? "sqlView" : (view.source ?? "")}
            title={sourceOf(view)}
          >
            {String(view.label)} <span className="sqlquery-tab-source">{isSqlView(view) ? "SQLView" : view.source ? SOURCE_LABELS[view.source] : "source unset"}</span>
          </button>
        ))}
      </div>
      {activeView ? (
        <div className="sqlquery-view-bar" data-testid="sqlquery-view-bar">
          <label>
            Table name{" "}
            <input
              value={String(activeView.label)}
              onChange={(e) => patchView(activeViewIndex, { label: e.target.value })}
              aria-label="Table name the SQL references"
              data-testid="sqlquery-view-label"
              disabled={!!composeUnavailable}
              spellCheck={false}
            />
          </label>
          {isSqlView(activeView) ? (
            <span className="pane-meta" data-testid="sqlquery-view-source">
              SQLView — built on {activeView.dependsOn.join(", ") || "nothing"}
            </span>
          ) : (
            <label>
              Reads{" "}
              <select
                value={activeView.source ?? ""}
                onChange={(e) => patchView(activeViewIndex, { source: e.target.value as ComposeSource })}
                aria-label="Which resources this view reads"
                data-testid="sqlquery-view-source"
                disabled={!!composeUnavailable}
              >
                <option value="" disabled>
                  choose a table
                </option>
                <option value="dataset">{SOURCE_LABELS.dataset}</option>
                <option value="measureReports">{SOURCE_LABELS.measureReports}</option>
              </select>
            </label>
          )}
          <span className="pane-meta">{isSqlView(activeView) ? "SQLView" : String(activeView.viewDefinition.resource)}</span>
          <button type="button" data-testid="sqlquery-remove-view" onClick={() => removeView(activeViewIndex)} disabled={!!composeUnavailable}>
            Remove
          </button>
        </div>
      ) : null}
      <textarea
        className="vd-editor sqlquery-editor"
        data-testid={activeView ? `sqlquery-view-editor` : "sqlquery-sql-editor"}
        value={activeView ? (drafts[activeViewIndex] ?? (isSqlView(activeView) ? JSON.stringify({ kind: activeView.kind, sql: activeView.sql, dependsOn: activeView.dependsOn }, null, 2) : JSON.stringify(activeView.viewDefinition, null, 2))) : doc.sql}
        onChange={(e) => (activeView ? setViewJson(activeViewIndex, e.target.value) : setSql(e.target.value))}
        spellCheck={false}
        wrap={activeView ? "soft" : "off"}
        readOnly={!!composeUnavailable}
        aria-label={activeView ? `View ${String(activeView.label)}` : "SQLQuery"}
      />
      {activeView && jsonErrors[activeViewIndex] ? (
        <div className="pane-error" role="alert" data-testid="sqlquery-json-error">
          Not valid JSON yet: {jsonErrors[activeViewIndex]}
        </div>
      ) : null}
      <div className="sqlquery-output" data-testid="sqlquery-output">
        <div className="sqlquery-output-tabs" role="tablist" aria-label="Composition output">
          {(
            [
              ["table", "Output table"],
              ["sql", "SQL"],
              ["diagnostics", `Diagnostics${diagnostics.length ? ` (${diagnostics.length})` : ""}`],
            ] as Array<[OutputTab, string]>
          ).map(([tab, label]) => (
            <button
              type="button"
              role="tab"
              key={tab}
              id={`sq-${entry.id}-out-${tab}`}
              aria-selected={outputTab === tab}
              className={outputTab === tab ? "active" : ""}
              onClick={() => setOutputTab(tab)}
              data-testid={`sqlquery-out-tab-${tab}`}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="sqlquery-output-body" data-testid={`sqlquery-out-${outputTab}`}>
          {/* Every tab's body is always rendered and hidden by the tab, so the run detail stays assertable. */}
          <div hidden={outputTab !== "table"}>
          {result?.rows ? (
            <div className="results-table-wrap">
              {result.ok === false && rowsFrom ? (
                // The last run failed and the table keeps the rows of the run before it: say so (REV-104).
                <div className="sqlquery-stale-rows" role="note" data-testid="compose-stale-rows" data-from={rowsFrom.label}>
                  {staleRowsCaption(rowsFrom.label, rowsFrom.rowCount)}
                </div>
              ) : null}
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
            <div className="pane-empty">{errors.length ? "The composition did not run — see Diagnostics." : `Run the ${targetLabel(target, views)} to see its rows.`}</div>
          )}
          </div>
          <div hidden={outputTab !== "sql"}>
          {result?.sql ? (
            <pre className="sqlquery-sql" data-testid="sqlquery-sql">
              {result.sql}
            </pre>
          ) : (
            <div className="pane-empty">The SQL shows once the composition has generated.</div>
          )}
          </div>
          <div hidden={outputTab !== "diagnostics"}>
          {diagnostics.length ? (
            <ul className="sqlquery-diagnostics" data-testid="sqlquery-diagnostics">
              {diagnostics.map((d, i) => (
                <li key={i} className={d.severity === "error" ? "pane-error" : "sqlquery-warning"}>
                  <strong>{d.severity}</strong> {d.message}
                </li>
              ))}
            </ul>
          ) : (
            <div className="pane-empty">{warnings.length === 0 && result?.ok ? "No diagnostics." : "No diagnostics yet."}</div>
          )}
          <section className="compose-how-it-ran" data-testid="compose-how-it-ran" aria-label={HOW_IT_RAN_TITLE}>
            <h3>{HOW_IT_RAN_TITLE}</h3>
            {!ran ? (
              <p className="compose-run-note">{NOT_RUN_YET}</p>
            ) : (
              <>
                <div className="compose-run-step" data-testid="compose-step-generate" data-status={ran.generate.status}>
                  {ran.generate.line}
                </div>
                {ran.createSql.map((v) => (
                  <pre className="compose-create-sql" data-testid={`compose-create-sql-${v.label}`} key={v.label}>
                    {v.create_sql}
                  </pre>
                ))}
                <div className="compose-run-step" data-testid="compose-step-create" data-status={ran.create.status}>
                  {ran.create.line}
                </div>
                {ran.create.status === "not_run" ? (
                  <span className="sqlquery-create-summary" data-testid="sqlquery-create-summary">
                    {ran.create.summary}
                  </span>
                ) : (
                  <details className="sqlquery-create-list" data-testid="sqlquery-create-list">
                    <summary data-testid="sqlquery-create-summary">{ran.create.summary}</summary>
                    <ul>
                      {ran.create.held.map((v) => (
                        <li key={v.label}>
                          <strong>{v.label}</strong> ({v.columns.length}): {v.columns.join(", ")}
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
                <div className="compose-run-step" data-testid="compose-step-execute" data-status={ran.execute.status}>
                  {ran.execute.line}
                </div>
                <div className="sqlquery-cache-report" data-testid="compose-cache-report" data-first-run={String(ran.firstRun)} data-run-seq={runSeq}>
                  {ran.report}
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
