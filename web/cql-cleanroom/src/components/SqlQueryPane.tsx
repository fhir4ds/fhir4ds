/**
 * SqlQueryPane — compose several ViewDefinitions in one SQLQuery.
 *
 * A SQLQuery composition is stored in the Views drawer like a ViewDefinition
 * (WorkspaceViewDefEntry with kind "sqlquery"); this pane edits and runs it.
 * Tabs: the SQL body, and each ViewDefinition by the table name it exposes
 * plus the source it reads — the loaded DATASET, or the MEASUREREPORTS the
 * CQL evaluation produced. Output tabs below: Output table / SQL / Diagnostics.
 *
 * The document text is the single source of truth (edits are persisted
 * through `onChange`); the run recomputes after the text or the reports
 * change (settings recalc delay), like the View pane. A ViewDefinition that
 * is not valid JSON yet stays editable and flagged; the last valid document
 * is what a run sees.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import type { ComposeDocument, ComposeSource, ComposeView } from "../../../shared/compose/composeDocument";
import {
  composeLibraryId,
  composeToBundle,
  isComposeDocument,
  newComposeView,
  serializeComposeDocument,
} from "../../../shared/compose/composeDocument";
import { workerRequest } from "./BootOverlay";
import type { ComposeSqlQueryResult } from "../lib/protocol";

export interface SqlQueryPaneProps {
  /** The stored composition (`entry.resource` is the ComposeDocument). */
  entry: { id: string; resource: Record<string, unknown> };
  /** The session's MeasureReports — what `measureReports` views read. */
  measureReports: Array<Record<string, unknown>> | null;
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
function parseLeniently(resource: Record<string, unknown> | null): ComposeDocument | null {
  return resource && isComposeDocument(resource) ? resource : null;
}

export function SqlQueryPane({ entry, measureReports, onChange, recalcMs, connected = false, onBusy }: SqlQueryPaneProps) {
  const doc = useMemo(() => parseLeniently(entry.resource), [entry.resource]);
  const [active, setActive] = useState<PartKey>("sql");
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [jsonErrors, setJsonErrors] = useState<Record<number, string>>({});
  const [outputTab, setOutputTab] = useState<OutputTab>("table");
  const [result, setResult] = useState<ComposeSqlQueryResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const commit = (mutate: (d: ComposeDocument) => void, resetsDrafts = false) => {
    const current = parseLeniently(entry.resource);
    if (!current) return;
    mutate(current);
    if (resetsDrafts) setDrafts({});
    onChange(JSON.parse(serializeComposeDocument(current)) as ComposeDocument);
  };

  const views = doc?.views ?? [];

  // Recompute after the document or the reports change (settings recalc
  // delay); never two runs at once.
  const docJson = entry.resource ? JSON.stringify(entry.resource) : "";
  const busyRef = useRef(false);
  const measureReportsJson = useMemo(() => JSON.stringify(measureReports ?? []), [measureReports]);
  // Composition is an in-browser capability; a connected server has no
  // endpoint for it, so the pane says so instead of failing per run.
  const canAutoRun = recalcMs > 0 && doc !== null && !connected;
  useEffect(() => {
    if (!canAutoRun) return;
    const t = setTimeout(() => {
      if (busyRef.current) return;
      void run();
    }, recalcMs);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docJson, measureReportsJson, canAutoRun, recalcMs]);

  async function run() {
    if (!doc || connected) return;
    busyRef.current = true;
    onBusy?.(true);
    setError(null);
    try {
      const resp = await workerRequest({ type: "compose_sqlquery", compose: doc, measure_reports: measureReports ?? [] });
      const env = JSON.parse((resp as { envelope: string }).envelope) as ComposeSqlQueryResult;
      setResult(env);
      setOutputTab(env.ok ? "table" : "diagnostics");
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
    commit((d) => {
      d.views[index].viewDefinition = parsed as Record<string, unknown>;
    });
  };

  const patchView = (index: number, patch: Partial<ComposeView>) =>
    commit((d) => {
      Object.assign(d.views[index], patch);
      // The canonical identifies the ViewDefinition; it follows the table name.
      if (patch.label !== undefined) {
        d.views[index].resource = `https://example.org/ViewDefinition/${patch.label || "view"}`;
      }
    });

  const removeView = (index: number) => {
    commit((d) => {
      d.views.splice(index, 1);
    }, true);
    setActive("sql");
  };

  const addView = () => {
    commit((d) => {
      d.views.push(newComposeView(d.views));
    }, true);
    setActive(`view:${views.length}`);
  };

  const downloadBundle = () => {
    if (!doc) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(composeToBundle(doc), null, 2)], { type: "application/fhir+json" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${composeLibraryId(doc)}.bundle.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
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

  return (
    <section className="pane view-pane sqlquery-pane" data-testid="sqlquery-pane">
      <header className="pane-header">
        <h2>SQLQuery composition</h2>
        <div className="pane-actions">
          <button type="button" data-testid="sqlquery-add-view" onClick={addView} title="Add another ViewDefinition to the composition">
            + View
          </button>
          <button
            type="button"
            data-testid="sqlquery-run"
            onClick={() => void run()}
            disabled={connected}
            title={connected ? "SQLQuery composition runs in the browser, not on a connected server" : "Run the composition now"}
          >
            Run
          </button>
          <button
            type="button"
            data-testid="sqlquery-download"
            onClick={downloadBundle}
            title="Download as a FHIR Bundle: the SQLQuery Library plus every ViewDefinition"
          >
            Download Bundle
          </button>
        </div>
      </header>
      {error && (
        <div className="pane-error" data-testid="sqlquery-error">
          {error}
        </div>
      )}
      {connected && (
        <div className="pane-error" data-testid="sqlquery-unsupported">
          SQLQuery composition runs in the browser. It is not available while the Cleanroom is connected to a server.
        </div>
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
            title={`${String(view.viewDefinition.resource)} — ${SOURCE_LABELS[view.source ?? "dataset"]}`}
          >
            {String(view.label)}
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
              spellCheck={false}
            />
          </label>
          <label>
            Reads{" "}
            <select
              value={activeView.source ?? "dataset"}
              onChange={(e) => patchView(activeViewIndex, { source: e.target.value as ComposeSource })}
              aria-label="Which resources this view reads"
              data-testid="sqlquery-view-source"
            >
              <option value="dataset">{SOURCE_LABELS.dataset}</option>
              <option value="measureReports">{SOURCE_LABELS.measureReports}</option>
            </select>
          </label>
          <span className="pane-meta">{String(activeView.viewDefinition.resource)}</span>
          <button type="button" data-testid="sqlquery-remove-view" onClick={() => removeView(activeViewIndex)}>
            Remove
          </button>
        </div>
      ) : null}
      <textarea
        className="vd-editor sqlquery-editor"
        data-testid={activeView ? `sqlquery-view-editor` : "sqlquery-sql-editor"}
        value={activeView ? (drafts[activeViewIndex] ?? JSON.stringify(activeView.viewDefinition, null, 2)) : doc.sql}
        onChange={(e) => (activeView ? setViewJson(activeViewIndex, e.target.value) : setSql(e.target.value))}
        spellCheck={false}
        wrap={activeView ? "soft" : "off"}
        aria-label={activeView ? `ViewDefinition ${String(activeView.label)}` : "SQLQuery"}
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
              <div className="pane-empty">The SQL shows once the composition has run.</div>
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
