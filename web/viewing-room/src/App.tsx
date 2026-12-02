/**
 * App: SQL-on-FHIR Viewing Room.
 *
 * Two-pane layout (design §4): left = FHIR RESOURCES (Editor|Browse tabs),
 * right = VIEWDEFINITION editor + output tabs (OUTPUT TABLE / SQL /
 * DIAGNOSTICS). No Run button for a composition (plan §6.8 a, Amendment 3):
 * the ACTIVE TAB runs by itself — when it changes, and after an edit's
 * debounce; Cmd/Ctrl+Enter is the explicit re-run. Auto-run on sample load.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Editor from "@monaco-editor/react";
import { BootStatus, composeSqlquery, flattenView, onBootStatus } from "./lib/engineClient";
import { boot as bootEngine } from "./lib/engineClient";
import { SQLQUERY_TARGET, type ComposeStepsEnvelope, type ComposeTarget } from "../../shared/compose/composeSteps";
import { staleRowsCaption, type ViewKind, type ViewKinds } from "../../shared/compose/composeReport";
import { DEFAULT_SAMPLE, Sample, SAMPLES, SUITE_LABELS, SampleSuite, activeSamples, parseResourcesInput, requestedSample, resourceStats, sampleResourcesUrl, sampleUrl } from "./lib/samples";
import { ResultsTable } from "./components/ResultsTable";
import { DiagnosticsList } from "./components/DiagnosticsList";
import { SqlView } from "./components/SqlView";
import { ComposeEditor } from "./components/ComposeEditor";
import { isComposeDocument, type ComposeDocument } from "./lib/compose";
import { ResourceDataViewer } from "./components/ResourceDataViewer";

type OutputTab = "table" | "sql" | "diagnostics";
type ResourcesTab = "editor" | "browse";

interface RunState {
  /** A run is requested and not completed yet: scheduled behind the debounce, or in the worker. */
  running: boolean;
  columns: string[];
  rows: Array<Record<string, unknown>>;
  sql: string | null;
  diagnostics: Array<{ code: string; severity?: string; message: string }> | null;
  ranAt: number | null;
  parsedResources: Array<Record<string, unknown>> | null;
  /** The composition's three steps, as the last run reported them (non-compose runs: null). */
  steps: ComposeStepsEnvelope | null;
  /** The editor texts this run was computed from (drives the "recalculating" badge). */
  ranWith: { vd: string; res: string } | null;
  /** Counts completed runs (the composition report line carries it as data-run-seq). */
  seq: number;
  /** The kinds of the views of the document AS RUN, in document order ("How this ran" names a view by kind). */
  viewKinds: ViewKinds;
  /** The node and row count of the last run that produced rows; the table shows them after a later run failed. */
  rowsFrom: { label: string; rowCount: number } | null;
}

const EMPTY_RUN: RunState = {
  running: false,
  columns: [],
  rows: [],
  sql: null,
  diagnostics: null,
  ranAt: null,
  parsedResources: null,
  steps: null,
  ranWith: null,
  seq: 0,
  viewKinds: [],
  rowsFrom: null,
};

const kindsOf = (doc: ComposeDocument): ViewKind[] => doc.views.map((v) => ("sql" in v && v.kind === "sqlView" ? "sqlView" : "viewDefinition"));

/** What started a run: the tab or the text (automatic), or Cmd/Ctrl+Enter (explicit). */
type RunCause = "auto" | "explicit";

const sameTarget = (a: ComposeTarget, b: ComposeTarget) => a.kind === b.kind && (a.kind === "sqlquery" || b.kind === "sqlquery" || a.index === b.index);

export default function App() {
  const [bootStatus, setBootStatus] = useState<BootStatus>({ phase: "idle" });
  const [resourcesText, setResourcesText] = useState("// loading sample…");
  const [vdText, setVdText] = useState("");
  const [sample, setSample] = useState<Sample | null>(null);
  const [run, setRun] = useState<RunState>(EMPTY_RUN);
  const [outputTab, setOutputTab] = useState<OutputTab>("table");
  const [sampleSetup, setSampleSetup] = useState<string[]>([]);
  const [resourcesTab, setResourcesTab] = useState<ResourcesTab>("browse");
  // A composition (several ViewDefinitions + one SQLQuery) is edited with
  // the tabbed ComposeEditor; everything else keeps the single JSON editor.
  // Unknown = the text is not JSON right now: keep the last known mode so a
  // half-typed edit never swaps the editor out from under the cursor.
  const composeShape = useMemo<ComposeDocument | "single" | "unknown">(() => {
    try {
      const parsed: unknown = JSON.parse(vdText);
      return isComposeDocument(parsed) ? parsed : "single";
    } catch {
      return "unknown";
    }
  }, [vdText]);
  const lastComposeRef = useRef(false);
  if (composeShape !== "unknown") lastComposeRef.current = composeShape !== "single";
  const composeMode = lastComposeRef.current;

  const vdRef = useRef<string>("");
  vdRef.current = vdText;
  const resRef = useRef<string>("");
  resRef.current = resourcesText;

  useEffect(() => onBootStatus(setBootStatus), []);

  // Boot the engine immediately on mount.
  useEffect(() => {
    void bootEngine().catch(() => {
      /* boot failures surface via bootStatus */
    });
  }, []);

  // The last LOADED sample content (dirty-guard baseline).
  const loadedRef = useRef<{ vd: string; res: string }>({ vd: "", res: "" });

  const loadSample = useCallback(async (s: Sample): Promise<{ vd: string; res: string; setup: string[] }> => {
    setSample(s);
    const setupUrl = s.setupUrl ? sampleUrl(s.setupUrl) : null;
    const [vd, res, setup] = await Promise.all([
      fetch(sampleUrl(s.vdUrl)).then((r) => {
        if (!r.ok) throw new Error(`sample VD fetch failed: ${s.vdUrl}`);
        return r.text();
      }),
      fetch(sampleResourcesUrl(s)).then((r) => {
        if (!r.ok) throw new Error(`sample resources fetch failed: ${s.resourcesUrl}`);
        return r.text();
      }),
      setupUrl
        ? fetch(setupUrl).then((r) => {
            if (!r.ok) throw new Error(`sample setup fetch failed: ${s.setupUrl}`);
            return r.text();
          })
        : Promise.resolve(null),
    ]);
    const vdText = vd.trimEnd() + "\n";
    const resText = res.trimEnd() + "\n";
    // setup.sql: build-time composition DDL; split on statement boundaries
    // (';' line-terminated) for statement-wise wasm replay.
    const setupStmts = setup
      ? setup.split(/;\s*\n/).map((t) => t.trim()).filter((t) => t.length > 0)
      : [];
    setVdText(vdText);
    setResourcesText(resText);
    loadedRef.current = { vd: vdText, res: resText };
    setSampleSetup(setupStmts);
    return { vd: vdText, res: resText, setup: setupStmts };
  }, []);

  // Auto-load the default sample once (auto-run on sample load only).
  // ?suite=<s> narrows the gallery; ?sample=<slug> then picks one of it
  // (deep links from the docs land directly on a step's live sample).
  const defaultLoaded = useRef(false);
  useEffect(() => {
    if (defaultLoaded.current) return;
    defaultLoaded.current = true;
    const { samples } = activeSamples();
    loadSample(requestedSample(samples) ?? samples[0] ?? DEFAULT_SAMPLE)
      // Pass the loaded text EXPLICITLY: refs update on render, and the
      // post-promise microtask can run before React commits the new state.
      .then((t) => void doRunRef.current?.(t.vd, t.res, t.setup))
      .catch((e) => console.error("sample load failed", e));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Live boot status for callbacks created once (their closure would otherwise
  // see the idle state forever).
  const bootRef = useRef(bootStatus);
  bootRef.current = bootStatus;
  // The node a run targets is the composer's ACTIVE TAB (owner, 2026-12-02:
  // "it just follows whichever tab is active"); nothing is stored beside the
  // document. The ref is what the auto-recalc and the Run button read.
  const [runTarget, setRunTargetState] = useState<ComposeTarget>(SQLQUERY_TARGET);
  // A tab change reports a fresh object every time; only a DIFFERENT node is a change.
  const setRunTarget = useCallback((next: ComposeTarget) => setRunTargetState((prev) => (sameTarget(prev, next) ? prev : next)), []);
  const runTargetRef = useRef<ComposeTarget>(SQLQUERY_TARGET);
  runTargetRef.current = runTarget;
  // Runs are never cancelled: the worker serves them in order. `running`
  // ("recalculating…") is true from the moment a run is SCHEDULED behind the
  // debounce until the LAST requested run has completed, so a second run
  // queued behind the first never blinks the badge off between them.
  const scheduled = useRef(0);
  const outstanding = useRef(0);
  const scheduleRun = useCallback(() => {
    scheduled.current += 1;
    setRun((r) => (r.running ? r : { ...r, running: true }));
  }, []);
  const doRun = useCallback(async (cause: RunCause, vdOverride?: string, resOverride?: string, setupOverride?: string[]) => {
    const vdTextNow = vdOverride ?? vdRef.current;
    const resTextNow = resOverride ?? resRef.current;
    scheduled.current = Math.max(0, scheduled.current - 1);
    outstanding.current += 1;
    setRun((r) => ({ ...r, running: true }));
    // Only an explicit run (Cmd/Ctrl+Enter, or loading a sample) moves the user
    // to the rows or to Diagnostics: a run the tab or the text started must
    // not pull the user out of what they were reading (§6.8 a).
    const land = (ok: boolean) => {
      if (cause === "explicit") setOutputTab(ok ? "table" : "diagnostics");
    };
    try {
    const ranWith = { vd: vdTextNow, res: resTextNow };
    let vd: Record<string, unknown>;
    try {
      vd = JSON.parse(vdTextNow);
    } catch (e) {
      setRun({
        ...EMPTY_RUN,
        running: true,
        diagnostics: [{ code: "vd_json_error", message: `ViewDefinition is not valid JSON: ${(e as Error).message}` }],
      });
      land(false);
      return;
    }
    const parsed = parseResourcesInput(resTextNow);
    if (parsed.error) {
      setRun({
        ...EMPTY_RUN,
        running: true,
        diagnostics: [{ code: "resources_parse_error", message: parsed.error }],
      });
      land(false);
      return;
    }
    // A SQLQuery composition runs as three steps (Generate · Create ·
    // Execute) for the active tab's node — the steps are reported in
    // Diagnostics; everything else is one flatten.
    if (isComposeDocument(vd)) {
      // A build that cannot compose says so once, up front — it never shows
      // an empty table (INV-4). The capability is UNKNOWN until boot
      // answers, and the initial sample auto-run fires long before that
      // (the sample fetch is milliseconds, the boot is tens of seconds), so
      // the guard refuses unless compose is affirmatively OK; the "run once
      // when ready" effect below re-fires the run after boot.
      if (!bootRef.current.compose?.ok) {
        return;
      }
      const steps = await composeSqlquery(vd, parsed.resources, runTargetRef.current, sample?.slug ?? "adhoc");
      // A failed run never yields an empty table: the last good rows stay (§6.7 e).
      const executed = steps.steps.execute.status === "ok";
      setRun((r) => ({
        running: true,
        columns: executed ? (steps.columns ?? []) : r.columns,
        rows: executed ? (steps.rows ?? []) : r.rows,
        rowsFrom: executed ? { label: steps.steps.execute.target_label ?? "", rowCount: (steps.rows ?? []).length } : r.rowsFrom,
        viewKinds: kindsOf(vd as ComposeDocument),
        sql: steps.ok ? (steps.sql ?? null) : r.sql,
        // A successful run carries diagnostics only when there is something to
        // say (lint notes, a retired view that could not be dropped).
        diagnostics: steps.diagnostics.length ? steps.diagnostics : steps.ok ? null : [],
        ranAt: Date.now(),
        parsedResources: parsed.resources,
        steps,
        ranWith,
        seq: r.seq + 1,
      }));
      land(steps.ok);
      return;
    }
    const env = await flattenView(vd, parsed.resources, setupOverride ?? sampleSetup);
    setRun((r) => ({
      running: true,
      columns: env.ok ? (env.columns ?? []) : [],
      rows: env.ok ? (env.rows ?? []) : [],
      rowsFrom: env.ok ? { label: "ViewDefinition", rowCount: (env.rows ?? []).length } : r.rowsFrom,
      viewKinds: [],
      sql: env.sql ?? null,
      diagnostics: env.diagnostics?.length ? env.diagnostics : null,
      ranAt: Date.now(),
      parsedResources: parsed.resources,
      steps: null,
      ranWith,
      seq: r.seq + 1,
    }));
    land(env.ok);
    } finally {
      outstanding.current -= 1;
      setRun((r) => ({ ...r, running: outstanding.current > 0 || scheduled.current > 0 }));
    }
  }, []);

  /** A sample load replaces the whole document: it runs at once and shows its rows (as before). */
  const doRunRef = useRef<((vd?: string, res?: string, setup?: string[]) => void) | null>(null);
  doRunRef.current = (vd?, res?, setup?) => void doRun(vd === undefined ? "auto" : "explicit", vd, res, setup);

  // AUTO-RECALC (Joel, S5): debounced auto-run on editor changes once the
  // engine is ready AND at least one run has happened (i.e. after the initial
  // sample auto-run). Rapid edits collapse to the latest text; the single
  // worker serializes runs naturally (postMessage queue) and the S3
  // staging-race fix made table reuse safe.
  // The tab I am on is what runs (plan §6.8 a): a tab change goes through the
  // SAME debounce, so rapid tab clicks collapse to the last one.
  const activeSuite = activeSamples().suite;
  const autoRunArmed = useRef(false);
  const engineReadyRef = useRef(false);
  engineReadyRef.current = bootStatus.phase === "ready";
  useEffect(() => {
    if (!engineReadyRef.current || !run.ranAt) return;
    autoRunArmed.current = true;
  }, [bootStatus.phase, run.ranAt]);
  useEffect(() => {
    if (!autoRunArmed.current) return;
    if (!engineReadyRef.current) return;
    scheduleRun();
    let fired = false;
    const t = window.setTimeout(() => {
      fired = true;
      void doRun("auto");
    }, 800);
    // A timer that is replaced (a newer edit or tab) never starts: that request is the newer one's.
    return () => {
      window.clearTimeout(t);
      if (!fired) scheduled.current = Math.max(0, scheduled.current - 1);
    };
    // vdText/resourcesText intentionally read via closure; doRun reads refs.
  }, [vdText, resourcesText, bootStatus.phase, runTarget, scheduleRun]);

  // BOOT-RETRY GAP (S6, Run-button removal): with no Run button, a failed
  // boot + Retry would leave stale (never-run) editors. When boot reaches
  // ready and NO run has completed yet, run once automatically.
  useEffect(() => {
    if (bootStatus.phase === "ready" && !run.ranAt && !run.running) {
      const t = window.setTimeout(() => void doRun("auto"), 200);
      return () => window.clearTimeout(t);
    }
  }, [bootStatus.phase, run.ranAt]); // eslint-disable-line react-hooks/exhaustive-deps

  // Cmd/Ctrl+Enter: the explicit re-run — always available, even when
  // nothing changed; a failure opens Diagnostics.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
        e.preventDefault();
        void doRun("explicit");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [doRun]);

  const engineReady = bootStatus.phase === "ready";

  // "recalculating…" badge (S5): a run is on its way (scheduled or in the
  // worker), or the editors changed since the last completed run. The texts
  // the run was computed from travel WITH the run state, so the badge clears
  // in the same render that shows the result (a ref updated in an effect
  // left it stuck until some unrelated re-render).
  const autoStale =
    run.running ||
    (autoRunArmed.current && run.ranAt !== null && run.ranWith !== null &&
      (vdText !== run.ranWith.vd || resourcesText !== run.ranWith.res));

  // Loaded-type summary feeding the 0-row hint (the Browse tab's summary
  // covers the pane-header role; the header itself was removed).
  const stats = resourceStats(run.parsedResources ?? []);

  // Dirty guard (Muse rec): switching samples with edited content asks first.
  const dirty = resourcesText !== loadedRef.current.res || vdText !== loadedRef.current.vd;

  const selectSample = useCallback(
    (s: Sample) => {
      if (dirty && !window.confirm("Editors have unsaved edits — load sample anyway?")) return;
      void loadSample(s).then((t) => doRunRef.current?.(t.vd, t.res, t.setup));
    },
    [dirty, loadSample],
  );

  // Splitter (Muse rec): pointer-drag + keyboard resizing between panes.
  const [splitPct, setSplitPct] = useState(40);
  const mainRef = useRef<HTMLDivElement | null>(null);
  const onSplitterKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowLeft") setSplitPct((p) => Math.max(15, p - 3));
    else if (e.key === "ArrowRight") setSplitPct((p) => Math.min(85, p + 3));
    else return;
    e.preventDefault();
  };
  const onSplitterPointerDown = (e: React.PointerEvent) => {
    e.preventDefault();
    const el = mainRef.current;
    if (!el) return;
    const move = (ev: PointerEvent) => {
      const rect = el.getBoundingClientRect();
      const pct = ((ev.clientX - rect.left) / rect.width) * 100;
      setSplitPct(Math.min(85, Math.max(15, pct)));
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  return (
    <div className="app">
      <header className="header">
        <h1>SQL-on-FHIR Viewing Room</h1>
        <span className="tagline">live imaging for SQL-on-FHIR views</span>
        <div className="header-spacer" />
        <select
          aria-label="Load a sample"
          title="Load a sample"
          value={sample?.slug ?? ""}
          onChange={(e) => {
            const s = SAMPLES.find((x) => x.slug === e.target.value);
            if (s) selectSample(s);
          }}
        >
          {!sample && <option value="" disabled>Load a sample…</option>}
          {(Object.keys(SUITE_LABELS) as SampleSuite[]).map((suite) => {
            const items = activeSamples().samples.filter((s) => s.suite === suite);
            if (!items.length) return null;
            return (
              <optgroup key={suite} label={SUITE_LABELS[suite]}>
                {items.map((s) => (
                  <option key={s.slug} value={s.slug}>
                    {s.name}
                  </option>
                ))}
              </optgroup>
            );
          })}
        </select>
        {activeSuite && (
          <button
            className="suite-filter-pill"
            data-testid="suite-filter"
            title="Clear the sample-suite filter"
            onClick={() => {
              const url = new URL(window.location.href);
              url.searchParams.delete("suite");
              window.location.href = url.href;
            }}
          >
            {SUITE_LABELS[activeSuite]} only ✕
          </button>
        )}
        {bootStatus.phase === "ready" ? (
          <span className="version-badge" data-testid="version-badge">
            fhir4ds {bootStatus.wheelVersion}
          </span>
        ) : bootStatus.phase === "error" ? (
          <span className="boot-status error" title={bootStatus.error}>
            engine boot failed
          </span>
        ) : (
          <span className="boot-status">
            {bootStatus.phase === "booting" ? "booting engine…" : "starting…"}
          </span>
        )}
        {autoStale && <span className="boot-status" data-testid="recalc-status">recalculating…</span>}
      </header>

      <div className="main" ref={mainRef}>
        <section className="pane pane-resources" aria-label="FHIR resources" style={{ flex: `${splitPct} 1 0%` }}>
          <div className="resources-tabs tab-strip" role="tablist" aria-label="Resources pane views">
            <button
              id="vr-res-tab-editor"
              role="tab"
              aria-selected={resourcesTab === "editor"}
              className={resourcesTab === "editor" ? "active" : ""}
              onClick={() => setResourcesTab("editor")}
            >
              Editor
            </button>
            <button
              id="vr-res-tab-browse"
              role="tab"
              aria-selected={resourcesTab === "browse"}
              className={resourcesTab === "browse" ? "active" : ""}
              onClick={() => setResourcesTab("browse")}
            >
              Browse
            </button>
          </div>
          <div className="pane-body">
            {resourcesTab === "editor" ? (
              <div className="editor-container" data-testid="resources-editor">
                <Editor
                  language="json"
                  value={resourcesText}
                  onChange={(v) => setResourcesText(v ?? "")}
                  onMount={(editor) => {
                    (window as any).__vrResourcesEditor = editor;
                  }}
                  theme="vs-dark"
                  options={{
                    minimap: { enabled: false },
                    fontSize: 12,
                    wordWrap: "on",
                    scrollBeyondLastLine: false,
                    automaticLayout: true,
                  }}
                />
              </div>
            ) : (
              <ResourceDataViewer
                resources={run.parsedResources ?? []}
                highlightTypes={vdResourceOf(vdText) ? [vdResourceOf(vdText)!] : null}
              />
            )}
          </div>
        </section>

        <div
          className="splitter"
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize panes (arrow keys)"
          tabIndex={0}
          onKeyDown={onSplitterKeyDown}
          onPointerDown={onSplitterPointerDown}
        />
        <section className="pane pane-viewdef" aria-label={composeMode ? "SQLQuery composition" : "ViewDefinition"} style={{ flex: `${100 - splitPct} 1 0%` }}>
          <div className="pane-header">{composeMode ? "SQLQuery composition" : "ViewDefinition"}</div>
          <div className="pane-body">
            {composeMode ? (
              <ComposeEditor
                text={vdText}
                onChange={setVdText}
                steps={run.steps}
                onTargetChange={setRunTarget}
                running={run.running}
                unavailable={bootStatus.compose && !bootStatus.compose.ok ? bootStatus.compose.reason ?? "the planner is missing" : null}
                runSeq={run.seq}
              />
            ) : (
            <div className="editor-container" style={{ flex: "0 0 38%" }} data-testid="vd-editor">
              <Editor
                language="json"
                value={vdText}
                onChange={(v) => setVdText(v ?? "")}
                onMount={(editor) => {
                  (window as any).__vrVdEditor = editor;
                }}
                theme="vs-dark"
                options={{
                  minimap: { enabled: false },
                  fontSize: 12,
                  wordWrap: "on",
                  scrollBeyondLastLine: false,
                  automaticLayout: true,
                }}
              />
            </div>
            )}
            <div className="output-tabs" style={{ flex: "1 1 62%" }}>
              <div
                className="tab-strip"
                role="tablist"
                aria-label="Output views"
                onKeyDown={(e) => {
                  const order: OutputTab[] = ["table", "sql", "diagnostics"];
                  const i = order.indexOf(outputTab);
                  if (e.key === "ArrowRight") setOutputTab(order[(i + 1) % order.length]);
                  else if (e.key === "ArrowLeft") setOutputTab(order[(i + order.length - 1) % order.length]);
                  else return;
                  e.preventDefault();
                }}
              >
                <button id="vr-tab-table" role="tab" aria-controls="vr-panel-table" aria-selected={outputTab === "table"} className={outputTab === "table" ? "active" : ""} onClick={() => setOutputTab("table")}>
                  Output table
                </button>
                <button id="vr-tab-sql" role="tab" aria-controls="vr-panel-sql" aria-selected={outputTab === "sql"} className={outputTab === "sql" ? "active" : ""} onClick={() => setOutputTab("sql")}>
                  SQL
                </button>
                <button id="vr-tab-diagnostics" role="tab" aria-controls="vr-panel-diagnostics" aria-selected={outputTab === "diagnostics"} className={outputTab === "diagnostics" ? "active" : ""} onClick={() => setOutputTab("diagnostics")}>
                  Diagnostics{run.diagnostics ? ` (${run.diagnostics.length})` : ""}
                </button>
              </div>
              <div className="output-body">
                <div className="tab-panel" id="vr-panel-table" role="tabpanel" aria-labelledby="vr-tab-table" hidden={outputTab !== "table"}>
                  {run.steps && !run.steps.ok && run.rowsFrom ? (
                    // The last run failed and the table keeps the rows of the run before it: say so (REV-104).
                    <div className="compose-stale-rows" role="note" data-testid="compose-stale-rows" data-from={run.rowsFrom.label}>
                      {staleRowsCaption(run.rowsFrom.label, run.rowsFrom.rowCount)}
                    </div>
                  ) : null}
                  <ResultsTable columns={run.columns} rows={run.rows} ranAt={run.ranAt} vdResource={vdResourceOf(vdText)} loadedTypes={stats.byType.map((t) => t.type).join(", ")} />
                </div>
                <div className="tab-panel" id="vr-panel-sql" role="tabpanel" aria-labelledby="vr-tab-sql" hidden={outputTab !== "sql"}>
                  <SqlView sql={run.sql} />
                </div>
                <div className="tab-panel" id="vr-panel-diagnostics" role="tabpanel" aria-labelledby="vr-tab-diagnostics" hidden={outputTab !== "diagnostics"}>
                  <DiagnosticsList diagnostics={run.diagnostics ?? []} steps={run.steps} runSeq={run.seq} viewKinds={run.viewKinds} />
                </div>
              </div>
            </div>
          </div>
        </section>
      </div>

      {!engineReady && bootStatus.phase !== "error" && (
        <div className="boot-overlay" data-testid="boot-overlay">
          <div className="spinner" />
          <div className="boot-message">
            Initializing in-browser SQL-on-FHIR engine (Pyodide + DuckDB-WASM)…
          </div>
        </div>
      )}
      {bootStatus.phase === "error" && (
        <div className="boot-overlay" data-testid="boot-overlay">
          <div className="boot-error">
            Engine boot failed: {bootStatus.error}
          </div>
          <button className="run-button" onClick={() => void bootEngine()}>
            Retry boot
          </button>
        </div>
      )}
    </div>
  );
}

function vdResourceOf(vdText: string): string | null {
  try {
    const vd = JSON.parse(vdText);
    return typeof vd?.resource === "string" ? vd.resource : null;
  } catch {
    return null;
  }
}
