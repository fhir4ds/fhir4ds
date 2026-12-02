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
 * The three steps — Generate · Create · Execute — are each observable here,
 * with a "run to here" action, a status, and one cache report line
 * (`compose-cache-report`: reused / regenerated / planner calls / CREATE
 * statements — counters, never a clock). The document text is the single
 * source of truth (edits persist through `onChange`); the run recomputes
 * after the text or the reports change (settings recalc delay).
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
import { composeReportLine, type ComposeStepsEnvelope } from "../../../shared/compose/composeSteps";
import { workerRequest } from "./BootOverlay";
import type { ComposeSqlQueryResult, ReportsProvenance, StopAfter } from "../lib/protocol";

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

/** "ok" | "failed" | "not_run" — the machine value journeys read; the label is for people. */
const statusOf = (status: string | undefined) => (status === "ok" || status === "failed" ? status : "not_run");
const statusLabel = (status: string | undefined) => statusOf(status).replace("_", " ");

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

  const commit = (mutate: (d: ComposeDocument) => void, resetsDrafts = false) => {
    if (!doc) return;
    const next = JSON.parse(JSON.stringify(doc)) as ComposeDocument;
    mutate(next);
    if (resetsDrafts) setDrafts({});
    onChange(JSON.parse(serializeComposeDocument(next)) as ComposeDocument);
  };

  const views = doc?.views ?? [];

  // Recompute after the document or the reports change (settings recalc
  // delay); never two runs at once.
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
  }, [docJson, measureReportsJson, canAutoRun, recalcMs]);

  async function run(stopAfter: StopAfter = "execute") {
    if (!doc || connected || composeUnavailable) return;
    busyRef.current = true;
    onBusy?.(true);
    setError(null);
    try {
      const resp = await workerRequest({
        type: "compose_sqlquery",
        compose: doc,
        stop_after: stopAfter,
        composition_id: entry.id,
        measure_reports: { reports: measureReports, provenance: reportsProvenance },
      });
      const env = JSON.parse((resp as { envelope: string }).envelope) as ComposeSqlQueryResult;
      setResult(env);
      setRunSeq((n) => n + 1);
      // A Generate- or Create-only run leaves the output tab where it is:
      // the table keeps the last Execute's rows (the last good result).
      if (stopAfter === "execute") setOutputTab(env.ok ? "table" : "diagnostics");
      if (!env.ok) {
        setError(env.diagnostics?.map((d) => d.message).join("; ") ?? "composition failed");
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setResult(null);
    } finally {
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
  const steps: ComposeStepsEnvelope | null = result;
  const generate = result?.steps.generate;
  const create = result?.steps.create;
  const createSummary = (() => {
    if (!create || create.status === "not_run") return null;
    const distinct = new Map<string, string[]>();
    for (const c of create.created) if (!distinct.has(c.label)) distinct.set(c.label, c.columns);
    return [...distinct.entries()];
  })();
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
            data-testid="sqlquery-run"
            onClick={() => void run()}
            disabled={connected || !!composeUnavailable}
            title={connected ? "SQLQuery composition runs in the browser, not on a connected server" : "Run the whole composition (Generate, Create, Execute)"}
          >
            Run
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
      <div className="sqlquery-steps" role="group" aria-label="Composition steps" data-testid="sqlquery-steps">
        {(["generate", "create", "execute"] as StopAfter[]).map((step, i) => (
          <button
            type="button"
            key={step}
            className="sqlquery-step"
            data-testid={`sqlquery-step-${step}`}
            data-status={statusOf(result?.steps[step].status)}
            disabled={connected || !!composeUnavailable}
            onClick={() => void run(step)}
            title={
              step === "generate"
                ? "Run to Generate: pure Python in Pyodide turns each view into a CREATE VIEW statement plus the query. Nothing touches the engine."
                : step === "create"
                  ? "Run to Create: DuckDB-WASM applies the generated statements and reports the views it holds, with their columns."
                  : "Run to Execute: the query runs over those views."
            }
          >
            <span>{["①", "②", "③"][i]}</span> {step[0].toUpperCase() + step.slice(1)}
            <span className="sqlquery-step-state">{statusLabel(result?.steps[step].status)}</span>
          </button>
        ))}
      </div>
      <div
        className="sqlquery-cache-report"
        data-testid="compose-cache-report"
        data-first-run={steps ? String(steps.cache.first_run) : undefined}
        data-run-seq={runSeq}
      >
        {composeReportLine(steps)}
      </div>
      {generate?.status === "failed" ? (
        <div className="pane-error" role="alert" data-testid="sqlquery-generate-error">
          {generate.failed?.error_type ?? "Error"}: {result?.diagnostics[0]?.message}
        </div>
      ) : null}
      {create && create.status !== "not_run" ? (
        <details className="sqlquery-create-list" data-testid="sqlquery-create-list">
          <summary data-testid="sqlquery-create-summary">
            DuckDB-WASM holds {createSummary?.length ?? 0} views{create.reused.length ? ` · ${create.reused.length} verified present` : ""}
            {create.create_statements ? ` · ${create.create_statements} created` : ""} · dropped {create.dropped.length}
          </summary>
          <ul>
            {(createSummary ?? []).map(([label, columns]) => (
              <li key={label}>
                <strong>{label}</strong> ({columns.length}): {columns.join(", ")}
              </li>
            ))}
          </ul>
        </details>
      ) : (
        <span className="sqlquery-create-summary" data-testid="sqlquery-create-summary">
          {create ? "" : "Create has not run — no view is in the engine yet."}
        </span>
      )}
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
          {outputTab === "table" ? (
            result?.ok && result.rows ? (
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
              <div className="pane-empty">
                {errors.length ? "The composition did not run — see Diagnostics." : "Run the composition to see its rows."}
              </div>
            )
          ) : null}
          {outputTab === "sql" ? (
            result?.sql ? (
              <pre className="sqlquery-sql" data-testid="sqlquery-sql">
                {result.sql}
              </pre>
            ) : (
              <div className="pane-empty">The SQL shows once the composition has generated.</div>
            )
          ) : null}
          {outputTab === "diagnostics" ? (
            diagnostics.length ? (
              <ul className="sqlquery-diagnostics" data-testid="sqlquery-diagnostics">
                {diagnostics.map((d, i) => (
                  <li key={i} className={d.severity === "error" ? "pane-error" : "sqlquery-warning"}>
                    <strong>{d.severity}</strong> {d.message}
                  </li>
                ))}
              </ul>
            ) : (
              <div className="pane-empty">{warnings.length === 0 && result?.ok ? "No diagnostics." : "No diagnostics yet."}</div>
            )
          ) : null}
        </div>
      </div>
    </section>
  );
}
