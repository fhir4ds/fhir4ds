/**
 * ComposeEditor: the right-pane editor for a SQLQuery composition.
 *
 * One tab per part — the SQL body, and each view (a ViewDefinition, or an
 * SQLView with its SQL and the views it is built on) by the table name it
 * exposes — over the same single-document model the rest of the app runs.
 * Every edit is committed by re-serialising the WHOLE document through
 * `onChange`, so the app's one source of truth, its dirty guard and its
 * auto-recalculation all keep working unchanged.
 *
 * Above the tabs: ONE Run button and the run line (feature plan §6.7,
 * Amendment 2). The tab that is active is the node that runs — the
 * SQLQuery, or a view — and the output is THAT node's rows; the line
 * (`compose-output-target`) always names the node that actually ran, so a
 * result is never mistaken for another tab's. The three steps (Generate ·
 * Create · Execute) and the cache counters are detail: they live in the
 * Diagnostics tab ("How this ran"), never on this surface.
 *
 * Editing is LENIENT: a label that is mid-word, or a view whose JSON is not
 * valid yet, stays editable. Validation happens when the composition runs
 * (in the worker), where problems are reported as diagnostics.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import Editor from "@monaco-editor/react";
import {
  composeLibraryId,
  composeToBundle,
  isComposeDocument,
  isSqlView,
  newComposeSqlView,
  newComposeView,
  resourceForLabel,
  serializeComposeDocument,
  type ComposeDocument,
  type ComposeView,
} from "../lib/compose";
import type { ComposeStepsEnvelope, ComposeTarget } from "../../../shared/compose/composeSteps";

interface Props {
  /** The full composition document as text (the app's source of truth). */
  text: string;
  onChange: (nextText: string) => void;
  /** The last run's envelope (null before the first run). */
  steps: ComposeStepsEnvelope | null;
  /** Run the composition for the active tab's node. */
  onRun: () => void;
  /** The active tab changed: this is the node the next run targets. */
  onTargetChange: (target: ComposeTarget) => void;
  running: boolean;
  /** Why composition is unavailable on this build, when it is (the composer is disabled and says so). */
  unavailable: string | null;
  /** Counts completed runs; lets a reader tell one run's report from the previous run's. */
  runSeq: number;
}

type PartKey = "sql" | `view:${number}`;

/** The document as far as its SHAPE goes, ignoring validation problems. */
export function parseComposeLeniently(text: string): ComposeDocument | null {
  try {
    const parsed: unknown = JSON.parse(text);
    return isComposeDocument(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

/** The JSON an editor tab shows for a view: the ViewDefinition, or the SQLView's own definition. */
export function viewTabJson(view: ComposeView): string {
  return isSqlView(view) ? JSON.stringify({ kind: view.kind, sql: view.sql, dependsOn: view.dependsOn }, null, 2) : JSON.stringify(view.viewDefinition, null, 2);
}

/** The node a tab stands for: the SQLQuery, or the view at document index `i`. */
export function tabTarget(key: PartKey): ComposeTarget {
  return key === "sql" ? { kind: "sqlquery" } : { kind: "view", index: Number(key.split(":")[1]) };
}

export function ComposeEditor({ text, onChange, steps, onRun, onTargetChange, running, unavailable, runSeq }: Props) {
  const doc = useMemo(() => parseComposeLeniently(text), [text]);
  const [active, setActive] = useState<PartKey>("sql");
  useEffect(() => {
    onTargetChange(tabTarget(active));
  }, [active]); // eslint-disable-line react-hooks/exhaustive-deps
  /** Per-view JSON as the user typed it; cleared when the view list changes. */
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [jsonErrors, setJsonErrors] = useState<Record<number, string>>({});
  const editors = useRef<Record<string, unknown>>({});

  const views = doc?.views ?? [];

  const commit = (mutate: (d: ComposeDocument) => void, resetsDrafts = false) => {
    const current = parseComposeLeniently(text);
    if (!current) return;
    mutate(current);
    if (resetsDrafts) setDrafts({});
    onChange(serializeComposeDocument(current));
  };

  const expose = (key: string, editor: unknown) => {
    editors.current[key] = editor;
    (window as any).__vrComposeEditors = editors.current;
  };

  // The app-wide editor hook (tests, focus handling) is the ACTIVE editor;
  // the document hook replaces the whole composition the way an edit would.
  const activeKey = active as string;
  useEffect(() => {
    (window as any).__vrComposeEditors = editors.current;
    (window as any).__vrVdEditor = editors.current[activeKey];
    (window as any).__vrComposeSetDocument = (next: string) => onChange(next);
    (window as any).__vrComposeDocument = () => text;
  });

  const setSql = (next: string | undefined) => {
    if (next === undefined) return;
    commit((d) => {
      d.sql = next;
    });
  };

  const setViewJson = (index: number, next: string) => {
    if (next === undefined) return;
    setDrafts((prev) => ({ ...prev, [index]: next }));
    let parsed: unknown;
    try {
      parsed = JSON.parse(next);
    } catch (e) {
      setJsonErrors((prev) => ({ ...prev, [index]: (e as Error).message }));
      return;
    }
    setJsonErrors((prev) => {
      const next_errors = { ...prev };
      delete next_errors[index];
      return next_errors;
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

  const renameView = (index: number, label: string) => {
    commit((d) => {
      const view = d.views[index];
      view.label = label;
      view.resource = resourceForLabel(view, label);
    });
  };

  const removeView = (index: number) => {
    commit((d) => {
      d.views.splice(index, 1);
    }, true);
    setActive("sql");
  };

  const addView = (make: (existing: ComposeView[]) => ComposeView) => {
    commit((d) => {
      d.views.push(make(d.views));
    }, true);
    setActive(`view:${views.length}`);
  };

  const downloadBundle = () => {
    if (!doc) return;
    const bundle = JSON.stringify(composeToBundle(doc), null, 2);
    const url = URL.createObjectURL(new Blob([bundle], { type: "application/fhir+json" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${composeLibraryId(doc)}.bundle.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  const generate = steps?.steps.generate;
  // The run line names the node that ACTUALLY ran (from the envelope), never
  // the tab that happens to be open now.
  const ranStatus = !steps ? "not_run" : steps.ok ? "ok" : "failed";
  const ranLabel = steps?.steps.execute.target_label ?? "SQLQuery";
  const runLine = !steps
    ? "Not run yet."
    : steps.ok
      ? `Ran ${ranLabel} · ${steps.steps.execute.row_count} rows`
      : `${ranLabel} could not run`;
  const activeLabel = active === "sql" ? "SQLQuery" : String(views[tabTarget(active).kind === "view" ? (tabTarget(active) as { index: number }).index : -1]?.label ?? "");

  return (
    <div className="editor-container" style={{ flex: "0 0 38%" }} data-testid="compose-editor">
      {unavailable ? (
        <div className="compose-unavailable" role="alert" data-testid="compose-unavailable">
          This build cannot compose SQLQueries: {unavailable}. The composition is shown read-only — it never shows an empty table.
        </div>
      ) : null}
      <div className="compose-run-bar">
        <button
          type="button"
          className="compose-run"
          data-testid="compose-run"
          disabled={running || !!unavailable}
          onClick={onRun}
          title="Run the composition for the tab you are on: the SQLQuery, or that view. The steps it took are in Diagnostics."
        >
          Run · {activeLabel}
        </button>
        <div
          className="compose-output-target"
          role="status"
          data-testid="compose-output-target"
          data-run-seq={runSeq}
          data-status={ranStatus}
          data-target={ranLabel}
        >
          {runLine}
        </div>
      </div>
      {generate?.status === "failed" ? (
        <div className="compose-generate-error" role="alert" data-testid="compose-generate-error">
          {generate.failed?.error_type ?? "Error"}: {steps?.diagnostics[0]?.message}
        </div>
      ) : null}
      <div className="compose-toolbar">
        <div className="tab-strip" role="tablist" aria-label="Composition parts" data-testid="compose-tabs">
          <button
            id="vr-compose-tab-sql"
            role="tab"
            aria-controls="vr-compose-panel"
            aria-selected={active === "sql"}
            className={active === "sql" ? "active" : ""}
            onClick={() => setActive("sql")}
            data-testid="compose-tab-sql"
          >
            SQLQuery
          </button>
          {views.map((view, i) => (
            <button
              key={i}
              id={`vr-compose-tab-view-${i}`}
              role="tab"
              aria-controls="vr-compose-panel"
              aria-selected={active === `view:${i}`}
              className={active === `view:${i}` ? "active" : ""}
              onClick={() => setActive(`view:${i}`)}
              data-testid={`compose-tab-view-${String(view.label)}`}
              title={isSqlView(view) ? `SQLView — built on ${view.dependsOn.join(", ") || "nothing"}` : `${String(view.viewDefinition.resource)} — ${view.resource}`}
            >
              {String(view.label)}
              {isSqlView(view) ? " ⚙" : ""}
            </button>
          ))}
          <button className="compose-add" onClick={() => addView(newComposeView)} data-testid="compose-add-view" title="Add another ViewDefinition to the composition" disabled={!!unavailable}>
            + View
          </button>
          <button className="compose-add" onClick={() => addView(newComposeSqlView)} data-testid="compose-add-sqlview" title="Add an SQLView: a view built on other views of this composition" disabled={!!unavailable}>
            + SQL view
          </button>
        </div>
        <button
          className="compose-download"
          onClick={downloadBundle}
          data-testid="compose-download"
          title="Download as a FHIR Bundle: the SQLQuery Library plus every view"
        >
          Download Bundle
        </button>
      </div>
      {active !== "sql" ? (
        <div className="compose-toolbar compose-view-bar" data-testid="compose-view-bar">
          <label>
            Table name{" "}
            <input
              value={String(views[Number(active.split(":")[1])]?.label ?? "")}
              onChange={(e) => renameView(Number(active.split(":")[1]), e.target.value)}
              aria-label="Table name the SQL references"
              data-testid="compose-view-label"
              spellCheck={false}
              disabled={!!unavailable}
            />
          </label>
          <span className="compose-resource-type">
            {(() => {
              const v = views[Number(active.split(":")[1])];
              return v ? (isSqlView(v) ? `SQLView · reads ${v.dependsOn.join(", ") || "nothing"}` : String(v.viewDefinition.resource)) : "";
            })()}
          </span>
          <button className="compose-remove" onClick={() => removeView(Number(active.split(":")[1]))} data-testid="compose-remove-view" disabled={!!unavailable}>
            Remove
          </button>
        </div>
      ) : null}
      <div id="vr-compose-panel" role="tabpanel" aria-labelledby={active === "sql" ? "vr-compose-tab-sql" : `vr-compose-tab-view-${active.split(":")[1]}`} className="compose-editor-host">
        <div hidden={active !== "sql"} className="compose-editor-pane">
          <Editor
            language="sql"
            value={doc?.sql ?? ""}
            onChange={setSql}
            onMount={(editor) => expose("sql", editor)}
            theme="vs-dark"
            options={monacoOptions}
          />
        </div>
        {views.map((view, i) => (
          <div key={i} hidden={active !== `view:${i}`} className="compose-editor-pane" data-testid={`compose-pane-view-${String(view.label)}`}>
            <Editor
              language="json"
              value={drafts[i] ?? viewTabJson(view)}
              onChange={(next) => setViewJson(i, next ?? "")}
              onMount={(editor) => expose(`view:${i}`, editor)}
              path={`compose-view-${i}`}
              theme="vs-dark"
              options={monacoOptions}
            />
            {jsonErrors[i] ? (
              <div className="compose-json-error" role="alert" data-testid="compose-json-error">
                Not valid JSON yet: {jsonErrors[i]}
              </div>
            ) : null}
          </div>
        ))}
      </div>
    </div>
  );
}

const monacoOptions = {
  minimap: { enabled: false },
  fontSize: 12,
  wordWrap: "on" as const,
  scrollBeyondLastLine: false,
  automaticLayout: true,
};
