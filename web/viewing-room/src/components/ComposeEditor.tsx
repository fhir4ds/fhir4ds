/**
 * ComposeEditor: the right-pane editor for a SQLQuery composition.
 *
 * One tab per part — the SQL body, and each ViewDefinition by the table
 * name it exposes — over the same single-document model the rest of the app
 * runs. Every edit is committed by re-serialising the WHOLE document through
 * `onChange`, so the app's one source of truth, its dirty guard and its
 * auto-recalculation all keep working unchanged.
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
  newComposeView,
  serializeComposeDocument,
  type ComposeDocument,
} from "../lib/compose";

interface Props {
  /** The full composition document as text (the app's source of truth). */
  text: string;
  onChange: (nextText: string) => void;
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

export function ComposeEditor({ text, onChange }: Props) {
  const doc = useMemo(() => parseComposeLeniently(text), [text]);
  const [active, setActive] = useState<PartKey>("sql");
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

  // The app-wide editor hook (tests, focus handling) is the ACTIVE editor.
  const activeKey = active as string;
  useEffect(() => {
    (window as any).__vrComposeEditors = editors.current;
    (window as any).__vrVdEditor = editors.current[activeKey];
  });

  const setSql = (next: string | undefined) => {
    if (next === undefined) return;
    commit((d) => {
      d.sql = next;
    });
  };

  const setViewJson = (index: number, next: string | undefined) => {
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
    commit((d) => {
      d.views[index].viewDefinition = parsed as Record<string, unknown>;
    });
  };

  const renameView = (index: number, label: string) => {
    commit((d) => {
      d.views[index].label = label;
      d.views[index].resource = `https://example.org/ViewDefinition/${label || "view"}`;
    });
  };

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

  if (!doc) {
    return (
      <div className="editor-container compose-unparsable" style={{ flex: "0 0 38%" }} data-testid="compose-editor" role="alert">
        The composition is not valid JSON. Fix it and it will reopen.
      </div>
    );
  }

  const activeIndex = /^view:(\d+)$/.exec(active);
  const activeView = activeIndex ? views[Number(activeIndex[1])] : undefined;
  const activeViewIndex = activeIndex ? Number(activeIndex[1]) : -1;
  const monacoOptions = {
    minimap: { enabled: false },
    fontSize: 12,
    wordWrap: "on" as const,
    scrollBeyondLastLine: false,
    automaticLayout: true,
  };
  const activeTabId = activeView ? `vr-compose-tab-view-${activeViewIndex}` : "vr-compose-tab-sql";

  return (
    <div className="editor-container" style={{ flex: "0 0 38%" }} data-testid="compose-editor">
      <div className="compose-toolbar">
        <div className="tab-strip" role="tablist" aria-label="Composition parts" data-testid="compose-tabs">
          <button
            id="vr-compose-tab-sql"
            role="tab"
            aria-controls="vr-compose-panel"
            aria-selected={!activeView}
            className={activeView ? "" : "active"}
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
              aria-selected={i === activeViewIndex}
              className={i === activeViewIndex ? "active" : ""}
              onClick={() => setActive(`view:${i}`)}
              data-testid={`compose-tab-view-${view.label}`}
              title={`${String(view.viewDefinition.resource)} — ${view.resource}`}
            >
              {String(view.label)}
            </button>
          ))}
          <button className="compose-add" onClick={addView} data-testid="compose-add-view" title="Add another ViewDefinition to the composition">
            + View
          </button>
        </div>
        <button
          className="compose-download"
          onClick={downloadBundle}
          data-testid="compose-download"
          title="Download as a FHIR Bundle: the SQLQuery Library plus every ViewDefinition"
        >
          Download Bundle
        </button>
      </div>
      {activeView ? (
        <div className="compose-toolbar compose-view-bar" data-testid="compose-view-bar">
          <label>
            Table name{" "}
            <input
              value={String(activeView.label)}
              onChange={(e) => renameView(activeViewIndex, e.target.value)}
              aria-label="Table name the SQL references"
              data-testid="compose-view-label"
              spellCheck={false}
            />
          </label>
          <span className="compose-resource-type">{String(activeView.viewDefinition.resource)}</span>
          <button className="compose-remove" onClick={() => removeView(activeViewIndex)} data-testid="compose-remove-view">
            Remove
          </button>
        </div>
      ) : null}
      <div id="vr-compose-panel" role="tabpanel" aria-labelledby={activeTabId} className="compose-editor-host">
        <div hidden={!!activeView} className="compose-editor-pane">
          <Editor
            language="sql"
            value={doc.sql}
            onChange={setSql}
            onMount={(editor) => expose("sql", editor)}
            theme="vs-dark"
            options={monacoOptions}
          />
        </div>
        {views.map((view, i) => (
          <div key={i} hidden={i !== activeViewIndex} className="compose-editor-pane" data-testid={`compose-pane-view-${String(view.label)}`}>
            <Editor
              language="json"
              value={drafts[i] ?? JSON.stringify(view.viewDefinition, null, 2)}
              onChange={(next) => setViewJson(i, next)}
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
