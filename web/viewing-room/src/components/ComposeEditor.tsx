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
 * NO Run button (feature plan §6.8 a, Amendment 3): the active tab runs by
 * itself — the app re-runs when the tab changes or the text is edited; the
 * run line (`compose-output-target`) always names the node that actually
 * ran, so a result is never mistaken for another tab's. Cmd/Ctrl+Enter is
 * the explicit re-run (handled by the app). The three steps (Generate ·
 * Create · Execute) and the cache counters are detail: they live in the
 * Diagnostics tab ("How this ran"), never on this surface.
 *
 * Every tab says its KIND in text — `SQLQuery`, `VD` (a ViewDefinition) or
 * `SQLView` — in the visible text and in the accessible name; colour is a
 * redundant cue (§6.8 b). ONE "+" button offers the two kinds of view (§6.8
 * c). An SQLView tab has a "Built on" checklist: the other views of the
 * document it is built on, by label (§6.8 d) — one field, one document, the
 * same `dependsOn` the JSON tab shows.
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
import type { ComposeTarget, ComposeStepsEnvelope } from "../../../shared/compose/composeSteps";
import { VIEW_KIND_LABEL, type ViewKind } from "../../../shared/compose/composeReport";

interface Props {
  /** The full composition document as text (the app's source of truth). */
  text: string;
  onChange: (nextText: string) => void;
  /** The last run's envelope (null before the first run). */
  steps: ComposeStepsEnvelope | null;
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

const indexActive = (key: PartKey): number => (key === "sql" ? -1 : Number(key.split(":")[1]));

export function ComposeEditor({ text, onChange, steps, onTargetChange, running, unavailable, runSeq }: Props) {
  const doc = useMemo(() => parseComposeLeniently(text), [text]);
  const [active, setActive] = useState<PartKey>("sql");
  useEffect(() => {
    onTargetChange(tabTarget(active));
  }, [active]); // eslint-disable-line react-hooks/exhaustive-deps
  /** Per-view JSON as the user typed it; cleared when the view list changes. */
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [jsonErrors, setJsonErrors] = useState<Record<number, string>>({});
  const editors = useRef<Record<string, unknown>>({});
  const [menuOpen, setMenuOpen] = useState(false);
  const addButton = useRef<HTMLButtonElement | null>(null);
  const firstMenuItem = useRef<HTMLButtonElement | null>(null);

  const views = doc?.views ?? [];
  const activeIndex = indexActive(active);
  const activeView = activeIndex >= 0 ? views[activeIndex] : undefined;
  const disabled = !!unavailable;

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

  // The "+" menu: focus lands on its first item when it opens; a click
  // outside closes it. The button itself is not "outside": its own click
  // toggles (pointerdown would otherwise close and the click re-open).
  useEffect(() => {
    if (!menuOpen) return;
    firstMenuItem.current?.focus();
    const onPointer = (e: PointerEvent) => {
      if (!(e.target instanceof Element) || !e.target.closest('[data-testid="compose-add-root"]')) setMenuOpen(false);
    };
    window.addEventListener("pointerdown", onPointer);
    return () => window.removeEventListener("pointerdown", onPointer);
  }, [menuOpen]);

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

  /** "Built on": tick or untick one base of an SQLView. The JSON tab shows the same array. */
  const setBuiltOn = (index: number, base: string, on: boolean) => {
    const dropDraft = () => {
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
    commit((d) => {
      const view = d.views[index];
      if (!isSqlView(view)) return;
      const has = view.dependsOn.includes(base);
      if (on && !has) view.dependsOn = [...view.dependsOn, base];
      if (!on && has) view.dependsOn = view.dependsOn.filter((l) => l !== base);
    });
    dropDraft();
  };

  const removeView = (index: number) => {
    commit((d) => {
      d.views.splice(index, 1);
    }, true);
    setActive("sql");
  };

  // Choosing from the "+" menu adds the view, opens its tab (the app then
  // runs it) and closes the menu.
  const addView = (make: (existing: ComposeView[]) => ComposeView) => {
    commit((d) => {
      d.views.push(make(d.views));
    }, true);
    setMenuOpen(false);
    addButton.current?.focus();
    setActive(`view:${views.length}`);
  };

  const chooseFromMenu = (make: (existing: ComposeView[]) => ComposeView) => {
    const next = make(views);
    addView(() => next);
  };

  const onAddKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" || e.key === " " || e.key === "ArrowDown") {
      e.preventDefault();
      setMenuOpen(true);
    }
  };

  const onMenuKeyDown = (e: React.KeyboardEvent) => {
    const items = ["compose-add-view", "compose-add-sqlview"].map((id) => document.getElementById(id)).filter((el): el is HTMLElement => el !== null);
    const at = items.findIndex((el) => el === document.activeElement);
    if (e.key === "Escape") {
      e.preventDefault();
      setMenuOpen(false);
      addButton.current?.focus();
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      (items[(at + 1) % items.length] ?? items[0])?.focus();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      (items[(at - 1 + items.length) % items.length] ?? items[0])?.focus();
    } else if (e.key === "Tab") {
      setMenuOpen(false);
    }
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
  const hint = activeView ? (isSqlView(activeView) ? "An SQLView is a named view other views and the query can build on — tick what it is built on." : undefined) : "Views are tables named by their label — e.g. FROM \"adults\".";

  return (
    <div className="editor-container" style={{ flex: "0 0 38%" }} data-testid="compose-editor">
      {unavailable ? (
        <div className="compose-unavailable" role="alert" data-testid="compose-unavailable">
          This build cannot compose SQLQueries: {unavailable}. The composition is shown read-only — it never shows an empty table.
        </div>
      ) : null}
      <div className="compose-run-bar">
        <div
          className="compose-output-target"
          role="status"
          data-testid="compose-output-target"
          data-run-seq={runSeq}
          data-status={ranStatus}
          data-target={ranLabel}
          data-running={String(running)}
        >
          {runLine}
        </div>
        {hint ? (
          <span className="compose-sql-hint" data-testid="compose-hint">
            {hint}
          </span>
        ) : null}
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
            aria-label="SQLQuery"
            className={`compose-tab-kind-sql${active === "sql" ? " active" : ""}`}
            onClick={() => setActive("sql")}
            data-testid="compose-tab-sql"
            data-kind="sqlquery"
          >
            <span className="compose-tab-kind">SQLQuery</span>
          </button>
          {views.map((view, i) => {
            const kind: ViewKind = isSqlView(view) ? "sqlView" : "viewDefinition";
            const label = String(view.label);
            return (
              <button
                key={i}
                id={`vr-compose-tab-view-${i}`}
                role="tab"
                aria-controls="vr-compose-panel"
                aria-selected={active === `view:${i}`}
                aria-label={`${VIEW_KIND_LABEL[kind]} ${label}`}
                className={`compose-tab-kind-${kind === "sqlView" ? "sqlview" : "vd"}${active === `view:${i}` ? " active" : ""}`}
                onClick={() => setActive(`view:${i}`)}
                data-testid={`compose-tab-view-${label}`}
                data-kind={kind}
                title={isSqlView(view) ? `SQLView — built on ${view.dependsOn.join(", ") || "nothing"}` : `${String(view.viewDefinition.resource)} — ${view.resource}`}
              >
                <span className="compose-tab-kind">{VIEW_KIND_LABEL[kind]}</span> {label}
              </button>
            );
          })}
          <span className="compose-add-root" data-testid="compose-add-root">
            <button
              type="button"
              className="compose-add"
              ref={addButton}
              aria-haspopup="menu"
              aria-expanded={menuOpen}
              aria-label="Add a view"
              onClick={() => setMenuOpen((open) => !open)}
              onKeyDown={onAddKeyDown}
              data-testid="compose-add"
              title="Add a view to the composition: a ViewDefinition, or an SQLView built on other views"
              disabled={disabled}
            >
              +
            </button>
            {menuOpen ? (
              <div className="compose-add-menu" role="menu" aria-label="Add a view" data-testid="compose-add-menu" onKeyDown={onMenuKeyDown}>
                <button
                  type="button"
                  role="menuitem"
                  id="compose-add-view"
                  ref={firstMenuItem}
                  className="compose-add-item"
                  onClick={() => chooseFromMenu(newComposeView)}
                  data-testid="compose-add-view"
                >
                  ViewDefinition…
                </button>
                <button type="button" role="menuitem" id="compose-add-sqlview" className="compose-add-item" onClick={() => chooseFromMenu(newComposeSqlView)} data-testid="compose-add-sqlview">
                  SQLView…
                  <span className="compose-add-hint">a named SQL view other views and the query can build on</span>
                </button>
              </div>
            ) : null}
          </span>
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
      {activeView ? (
        <div className="compose-toolbar compose-view-bar" data-testid="compose-view-bar">
          <label>
            Table name{" "}
            <input
              value={String(activeView.label ?? "")}
              onChange={(e) => renameView(activeIndex, e.target.value)}
              aria-label="Table name the SQL references"
              data-testid="compose-view-label"
              spellCheck={false}
              disabled={disabled}
            />
          </label>
          <span className="compose-resource-type">
            {isSqlView(activeView) ? `SQLView · reads ${activeView.dependsOn.join(", ") || "nothing"}` : String(activeView.viewDefinition.resource)}
          </span>
          {isSqlView(activeView) ? (
            <fieldset className="compose-depends" data-testid="compose-depends-on">
              <legend>Built on</legend>
              {views.length <= 1 ? <span className="compose-depends-none">no other view yet — add one with +</span> : null}
              {views.map((other, j) =>
                j === activeIndex ? null : (
                  <label key={j} className="compose-depends-item" data-kind={isSqlView(other) ? "sqlView" : "viewDefinition"}>
                    <input
                      type="checkbox"
                      checked={activeView.dependsOn.includes(String(other.label))}
                      onChange={(e) => setBuiltOn(activeIndex, String(other.label), e.target.checked)}
                      aria-label={`Built on ${VIEW_KIND_LABEL[isSqlView(other) ? "sqlView" : "viewDefinition"]} ${String(other.label)}`}
                      data-testid={`compose-depends-on-${String(other.label)}`}
                      data-kind={isSqlView(other) ? "sqlView" : "viewDefinition"}
                      disabled={disabled}
                    />
                    <span className={`compose-tab-kind compose-tab-kind-${isSqlView(other) ? "sqlview" : "vd"}`}>{VIEW_KIND_LABEL[isSqlView(other) ? "sqlView" : "viewDefinition"]}</span> {String(other.label)}
                  </label>
                ),
              )}
            </fieldset>
          ) : null}
          <button className="compose-remove" onClick={() => removeView(activeIndex)} data-testid="compose-remove-view" disabled={disabled}>
            Remove
          </button>
        </div>
      ) : null}
      <div id="vr-compose-panel" role="tabpanel" aria-labelledby={active === "sql" ? "vr-compose-tab-sql" : `vr-compose-tab-view-${activeIndex}`} className="compose-editor-host">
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
