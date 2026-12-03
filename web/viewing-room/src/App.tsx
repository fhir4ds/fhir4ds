/**
 * App: SQL-on-FHIR Viewing Room.
 *
 * Two-pane layout (design §4): left = FHIR RESOURCES (Editor|Browse tabs),
 * right = VIEWDEFINITION editor + output tabs (OUTPUT TABLE / SQL /
 * DIAGNOSTICS). Every document that is not an OMOP Library opens on the
 * composition canvas (plan §6.9 g, Amendment 4): a single-ViewDefinition
 * sample is lifted to a one-node composition, so every non-OMOP sample is
 * the same screen. No Run button for a composition (plan §6.8 a, Amendment
 * 3): the ACTIVE TAB runs by itself — when it changes, and after an edit's
 * debounce; Cmd/Ctrl+Enter is the explicit re-run. Auto-run on sample load.
 * The run's status is one quiet line in the results footer (`compose-status`).
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Editor from "@monaco-editor/react";
import { BootStatus, composeSqlquery, flattenView, onBootStatus } from "./lib/engineClient";
import { boot as bootEngine } from "./lib/engineClient";
import type { ComposeStepsEnvelope } from "../../shared/compose/composeSteps";
import type { ViewKinds } from "../../shared/compose/composeReport";
import { statusLine, type NodeKind, type NodeRef, type RowsFrom, type RunStatus } from "../../shared/compose/composeStatus";
import { DEFAULT_SAMPLE, Sample, SAMPLES, SUITE_LABELS, SampleSuite, activeSamples, parseResourcesInput, requestedSample, resourceStats, sampleResourcesUrl, sampleUrl } from "./lib/samples";
import { ResultsTable } from "./components/ResultsTable";
import { DiagnosticsList } from "./components/DiagnosticsList";
import { SqlView } from "./components/SqlView";
import { ComposeEditor } from "./components/ComposeEditor";
import { isQueryNode, migrateComposeDocument, serializeComposeDocument, type ComposeDocument } from "./lib/compose";
import type { NodeTarget } from "./lib/protocol";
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
  /** The kinds of the document's nodes AS RUN, in document order ("How this ran" names a node by kind). */
  viewKinds: ViewKinds;
  /** The node whose rows the table shows — the last run that produced them; after a later run failed the footer says whose they are. */
  rowsFrom: RowsFrom | null;
  /** The last run of a composition node: what the footer's status line says (null: no composition run yet). */
  status: RunStatus | null;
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
  status: null,
};

const kindsOf = (doc: ComposeDocument): NodeKind[] => doc.nodes.map((n) => (isQueryNode(n) ? "query" : "view"));

const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

/** An OMOP SQLQuery Library: the one document that does NOT open on the canvas (its views come from the wheel's manifest; bridged after v0.0.28). */
const isOmopLibrary = (value: unknown): boolean => typeof value === "object" && value !== null && (value as { resourceType?: unknown }).resourceType === "Library";

type DocShape = { mode: "library" } | { mode: "compose"; doc: ComposeDocument } | { mode: "unreadable" };

/** What the right-hand editor shows: read from the text alone. */
function shapeOf(text: string): DocShape {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { mode: "unreadable" };
  }
  if (isOmopLibrary(parsed)) return { mode: "library" };
  const doc = migrateComposeDocument(parsed);
  return doc ? { mode: "compose", doc } : { mode: "unreadable" };
}

/** What started a run: the tab or the text (automatic), or Cmd/Ctrl+Enter (explicit). */
type RunCause = "auto" | "explicit";

const sameTarget = (a: NodeTarget | null, b: NodeTarget | null) => a === b || (a !== null && b !== null && a.index === b.index);

export default function App() {
  const [bootStatus, setBootStatus] = useState<BootStatus>({ phase: "idle" });
  const [resourcesText, setResourcesText] = useState("// loading sample…");
  const [vdText, setVdText] = useState("");
  const [sample, setSample] = useState<Sample | null>(null);
  // `doRun` is created once (its closure would otherwise see the first render's `sample` forever):
  // the composition id of a run is the LOADED sample's slug, read through this ref.
  const sampleRef = useRef<Sample | null>(null);
  sampleRef.current = sample;
  const [run, setRun] = useState<RunState>(EMPTY_RUN);
  const [outputTab, setOutputTab] = useState<OutputTab>("table");
  const [sampleSetup, setSampleSetup] = useState<string[]>([]);
  const [resourcesTab, setResourcesTab] = useState<ResourcesTab>("browse");
  // A composition (any number of Views and Queries) is edited on the canvas;
  // only an OMOP Library keeps the single JSON editor. Unreadable = the text
  // is not a document right now: keep the last known mode so a half-typed
  // edit never swaps the editor out from under the cursor.
  const shape = useMemo(() => shapeOf(vdText), [vdText]);
  const lastComposeRef = useRef(true);
  if (shape.mode !== "unreadable") lastComposeRef.current = shape.mode === "compose";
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
    const vdText = liftSample(vd);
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
  // document. null = the composer has not reported yet: the document's LAST
  // node (a composition's entry — the node the first run opens on).
  const [runTarget, setRunTargetState] = useState<NodeTarget | null>(null);
  // A tab change reports a fresh object every time; only a DIFFERENT node is a change.
  const setRunTarget = useCallback((next: NodeTarget) => setRunTargetState((prev) => (sameTarget(prev, next) ? prev : next)), []);
  const runTargetRef = useRef<NodeTarget | null>(null);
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
    // A request refused before anything runs (the document is not JSON, the
    // resources are not resources) is a FAILED run: it is reported, and the
    // last good rows stay on screen, named by the footer (RV-A3-07).
    const refused = (code: string, message: string) => {
      setRun((r) => ({
        ...r,
        running: true,
        steps: null,
        status: { node: r.status?.node ?? null, ok: false, elapsedMs: null },
        diagnostics: [{ code, message }],
        ranAt: r.ranAt,
        ranWith,
        seq: r.seq + 1,
      }));
      land(false);
    };
    let vd: unknown;
    try {
      vd = JSON.parse(vdTextNow);
    } catch (e) {
      refused("vd_json_error", `The composition is not valid JSON: ${(e as Error).message}`);
      return;
    }
    const parsed = parseResourcesInput(resTextNow);
    if (parsed.error) {
      refused("resources_parse_error", parsed.error);
      return;
    }
    // A composition runs as three steps (Generate · Create · Execute) for
    // the active tab's node — the steps are reported in Diagnostics.
    // Everything else (an OMOP Library, or text that is no document) is one flatten.
    const compose = isOmopLibrary(vd) ? null : migrateComposeDocument(vd);
    if (!compose && !isOmopLibrary(vd)) {
      refused("vd_not_a_document", "The text is neither an OMOP Library nor a composition (a ViewDefinition or a compose document).");
      return;
    }
    if (compose) {
      // A build that cannot compose says so once, up front — it never shows
      // an empty table (INV-4). The capability is UNKNOWN until boot
      // answers, and the initial sample auto-run fires long before that
      // (the sample fetch is milliseconds, the boot is tens of seconds), so
      // the guard refuses unless compose is affirmatively OK; the "run once
      // when ready" effect below re-fires the run after boot.
      if (!bootRef.current.compose?.ok) {
        return;
      }
      // A LOADED sample opens on its last node (the tab the composer opens on), whatever tab the
      // PREVIOUS sample was on: `runTarget` still names that tab until the new composer reports.
      const target: NodeTarget =
        vdOverride !== undefined ? { kind: "node", index: compose.nodes.length - 1 } : (runTargetRef.current ?? { kind: "node", index: compose.nodes.length - 1 });
      const node = compose.nodes[target.index];
      if (!node) {
        // Well-shaped with no node: nothing there is to run (plan §6.9 a).
        setRun((r) => ({ ...r, running: true, status: { node: null, ok: false, elapsedMs: null }, seq: r.seq + 1, ranWith }));
        land(false);
        return;
      }
      const nodeRef: NodeRef = { kind: isQueryNode(node) ? "query" : "view", label: node.label };
      const started = performance.now();
      const steps = await composeSqlquery(compose, parsed.resources, target, sampleRef.current?.slug ?? "adhoc");
      const elapsedMs = performance.now() - started;
      // A failed run never yields an empty table: the last good rows stay (§6.7 e).
      const executed = steps.steps.execute.status === "ok";
      const rowCount = (steps.rows ?? []).length;
      setRun((r) => ({
        running: true,
        columns: executed ? (steps.columns ?? []) : r.columns,
        rows: executed ? (steps.rows ?? []) : r.rows,
        rowsFrom: executed ? { ...nodeRef, rowCount } : r.rowsFrom,
        viewKinds: kindsOf(compose),
        sql: steps.ok ? (steps.sql ?? null) : r.sql,
        status: steps.ok ? { node: nodeRef, ok: true, rowCount, elapsedMs } : { node: nodeRef, ok: false, elapsedMs },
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
    const env = await flattenView(vd as Record<string, unknown>, parsed.resources, setupOverride ?? sampleSetup);
    setRun((r) => ({
      running: true,
      columns: env.ok ? (env.columns ?? []) : [],
      rows: env.ok ? (env.rows ?? []) : [],
      rowsFrom: env.ok ? { kind: "view", label: String((vd as { name?: unknown }).name ?? "ViewDefinition"), rowCount: (env.rows ?? []).length } : r.rowsFrom,
      viewKinds: [],
      status: null,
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

  const activeResource = activeResourceOf(vdText, runTarget);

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
                highlightTypes={activeResource ? [activeResource] : null}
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
        <section className="pane pane-viewdef" aria-label={composeMode ? "Composition" : "ViewDefinition"} style={{ flex: `${100 - splitPct} 1 0%` }}>
          <div className="pane-header">{composeMode ? "Composition" : "ViewDefinition"}</div>
          <div className="pane-body">
            {composeMode ? (
              // Keyed by the loaded sample: a sample load is a new composition, and opens on its last node.
              <ComposeEditor
                key={sample?.slug ?? "adhoc"}
                text={vdText}
                onChange={setVdText}
                onTargetChange={setRunTarget}
                unavailable={bootStatus.compose && !bootStatus.compose.ok ? bootStatus.compose.reason ?? "the planner is missing" : null}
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
                  <ResultsTable columns={run.columns} rows={run.rows} ranAt={run.ranAt} vdResource={activeResource} loadedTypes={stats.byType.map((t) => t.type).join(", ")} />
                  {composeMode ? (
                    // The run's status: ONE quiet line under the table (plan §6.9 c) — the journeys' run signal (`data-run-seq`).
                    <div
                      className="compose-status"
                      role="status"
                      data-testid="compose-status"
                      data-run-seq={run.seq}
                      data-status={run.status ? (run.status.ok ? "ok" : "failed") : "not_run"}
                      data-target={run.status?.node?.label ?? ""}
                      data-kind={run.status?.node?.kind ?? ""}
                      data-running={String(run.running)}
                    >
                      <span data-testid="compose-status-line">{statusLine(run.status, run.rowsFrom)}</span>
                      {run.status && !run.status.ok ? (
                        <span className="compose-rerun-hint" data-testid="compose-rerun-hint">
                          {" "}· Press {isMac ? "⌘" : "Ctrl"}+Enter to run again
                        </span>
                      ) : null}
                    </div>
                  ) : null}
                </div>
                <div className="tab-panel" id="vr-panel-sql" role="tabpanel" aria-labelledby="vr-tab-sql" hidden={outputTab !== "sql"}>
                  <SqlView sql={run.sql} />
                </div>
                <div className="tab-panel" id="vr-panel-diagnostics" role="tabpanel" aria-labelledby="vr-tab-diagnostics" hidden={outputTab !== "diagnostics"}>
                  <DiagnosticsList diagnostics={run.diagnostics ?? []} steps={run.steps} runSeq={run.seq} viewKinds={run.viewKinds} queryLabel={run.status?.node?.kind === "query" ? run.status.node.label : undefined} />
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

/**
 * The resource the view on screen reads (the 0-row hint and the Browse
 * highlight name it): an OMOP Library has none; a composition names its
 * ACTIVE node's — or its last node, before the composer has reported.
 */
function activeResourceOf(text: string, target: NodeTarget | null): string | null {
  const shape = shapeOf(text);
  if (shape.mode !== "compose") return null;
  const node = shape.doc.nodes[target?.index ?? shape.doc.nodes.length - 1];
  return node && !isQueryNode(node) && typeof node.viewDefinition.resource === "string" ? node.viewDefinition.resource : null;
}

/**
 * Every non-Library sample opens on the canvas (plan §6.9 g): a composition
 * is read through the migration (a persisted v2 document becomes v3), a
 * single ViewDefinition becomes a one-node composition. A Library keeps its
 * own text; text that is not JSON is passed through for the run to report.
 */
function liftSample(text: string): string {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return text.trimEnd() + "\n";
  }
  if (isOmopLibrary(parsed)) return text.trimEnd() + "\n";
  const doc = migrateComposeDocument(parsed);
  if (!doc) throw new Error(`the sample is neither an OMOP Library nor a composition (a ViewDefinition or a compose document): ${text.slice(0, 80)}`);
  return serializeComposeDocument(doc);
}
