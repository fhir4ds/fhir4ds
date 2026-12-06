/**
 * ComposePane: the shared composer right pane (R21 as corrected by R24) —
 * ONE implementation of everything about the SELECTED node:
 *
 *   the composer box: [the `tabs` slot: the viewing room's tab strip] +
 *   the node bar (label, the app's `nodeBarExtra`, SQL | JSON, "Depends on"
 *   picker and badges) + the node's editor;
 *   the code | output boundary (R14): draggable, ArrowUp/ArrowDown, with
 *   MEASURED limits (the composer keeps its chrome plus about five code
 *   lines; the output keeps its tab strip, a status line and three rows);
 *   the output: OUTPUT TABLE (errors and warnings ABOVE the table — the
 *   notice block; there is no Diagnostics tab anywhere) | SQL with "How
 *   this ran"; and the run's status: ONE quiet line in the results footer.
 *
 * The pane renders; the app decides. It takes the document as text and
 * commits every edit through `onChange` (the app's one source of truth,
 * dirty guard and auto-recalculation keep working), reports the active node
 * (`onActiveLabelChange`, `onTargetChange`) and receives the last run's
 * result as `run` — whatever transport produced it (a worker, an engine
 * client, staged MeasureReports). It imports no app module.
 *
 * Mount it inside a flex column (`display: flex; flex-direction: column`)
 * that has a height: the box takes `codePct` of it, the output the rest.
 */

import { forwardRef, useImperativeHandle, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent, type ReactNode, type Ref } from "react";
import { ComposeEditor, type ComposeEditorHandle, type ComposeEditorProps } from "./ComposeEditor";
import { ComposeNotice } from "./ComposeNotice";
import { HowItRan } from "./HowItRan";
import { ResultsTable } from "./ResultsTable";
import { SqlView } from "./SqlView";
import type { ComposeNode } from "../../shared/compose/composeDocument";
import { pendingOf } from "../../shared/compose/composeStatus";
import type { ComposeEditorState, OutputTab, RunEnvelope } from "./types";

const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

export interface ComposePaneProps {
  /** The full composition document as text (the app's source of truth). */
  text: string;
  onChange: (nextText: string) => void;
  /** The open node, by label. `null` opens the LAST node (a composition's entry). Controlled: the pane reports every change. */
  activeLabel: string | null;
  onActiveLabelChange: (label: string | null) => void;
  /** The active node changed: this is the node the next run targets (`{kind: "node", index}`). */
  onTargetChange: ComposeEditorProps["onTargetChange"];
  /** The last run, as the app's transport reported it (null: nothing has run). */
  run: RunEnvelope | null;
  /** The open output tab and its change (an explicit run lands on the table, where its error shows). */
  outputTab: OutputTab;
  onOutputTabChange: (tab: OutputTab) => void;
  /**
   * R30: render the pane's OWN output region (the code | output boundary, the
   * output table, the SQL tab with "How this ran"). The viewing room's right
   * pane is the whole story and keeps it (`true`, the default); the CQL
   * Cleanroom shows results in its console instead, so it mounts the editor
   * alone (`false`) and the SAME components (notice, table, status line,
   * HowItRan) render there — one implementation, two places.
   */
  showOutput?: boolean;
  /** Why composition is unavailable on this build, when it is: the composer is disabled and says so; the composition stays readable. */
  unavailable: string | null;
  /** The resource type of the node on screen — the 0-row hint names it (`resource="Patient"`). Null for a Query. */
  vdResource: string | null;
  /** The tab strip slot (the viewing room's `ComposeTabStrip`). An app that lists its nodes elsewhere (R24) mounts none. */
  tabs?: ReactNode;
  /** The app's own control(s) on the node bar, after the label (the Cleanroom's per-View source selector). */
  nodeBarExtra?: (node: ComposeNode) => ReactNode;
  /** Called after every render with the pane's editors (an app's test and focus hooks). */
  editorState?: (state: ComposeEditorState) => void;
  /** Change it to remount the pane's editing state (drafts, open views, split) — a newly LOADED composition is a new pane. */
  resetKey?: string;
  /**
   * The identity of the loaded document, forwarded to the editor: a new value drops every per-node
   * draft. `resetKey` remounts the pane, which clears them too — but an app that re-loads the SAME
   * sample keeps its slug, so the identity has to carry the load as well (REV-W-002).
   *
   * REQUIRED (ARCH-031): it is a cache key, so its absence must not be expressible.
   */
  documentId: string;
}

export interface ComposePaneHandle extends ComposeEditorHandle {}

/** The code's share of the pane at mount, in percent (not persisted — the apps persist no pane size). */
const INITIAL_CODE_PCT = 38;
const FALLBACK_LIMITS = { min: 15, max: 85 };

export const ComposePane = forwardRef<ComposePaneHandle, ComposePaneProps>(function ComposePane(
  { text, onChange, activeLabel, onActiveLabelChange, onTargetChange, run, outputTab, onOutputTabChange, unavailable, vdResource, tabs, nodeBarExtra, editorState, resetKey, documentId, showOutput = true },
  ref: Ref<ComposePaneHandle>,
) {
  const editor = useRef<ComposeEditorHandle | null>(null);
  useImperativeHandle(ref, () => ({
    addView: () => editor.current?.addView(),
    addQuery: () => editor.current?.addQuery(),
    addQueryFromLibrary: () => editor.current?.addQueryFromLibrary(),
    openJson: () => editor.current?.openJson(),
  }));

  // The boundary between the code and the output (R14): the code's share of the pane's
  // height, in percent. Draggable, and ArrowUp/ArrowDown on it (not persisted).
  const [codePct, setCodePct] = useState(INITIAL_CODE_PCT);
  /** The boundary's limits now, in percent of the pane (kept in state so the handle's aria values match the clamp). */
  const [codeLimits, setCodeLimits] = useState(FALLBACK_LIMITS);
  /** The pane's own container (the flex column the app mounts it in): read from the boundary's parent, so the pane adds no wrapper element. */
  const splitter = useRef<HTMLDivElement | null>(null);
  const paneOf = () => splitter.current?.parentElement ?? null;
  /** The composer keeps its chrome (the tab strip and the node bar) plus about five code lines; the output keeps its tab strip, a status line and about three rows. With many tabs the chrome is taller, so the floor is measured, not fixed. */
  const codeLimitValues = () => {
    const body = paneOf();
    if (!body) return FALLBACK_LIMITS;
    const height = body.getBoundingClientRect().height;
    if (height <= 0) return FALLBACK_LIMITS;
    const bars = body.querySelector('[data-testid="compose-editor"]');
    if (!bars) return FALLBACK_LIMITS;
    const chrome = Array.from(bars.children).filter((el): el is HTMLElement => el instanceof HTMLElement && el.classList.contains("compose-toolbar")).reduce((sum, el) => sum + el.getBoundingClientRect().height, 0);
    const min = Math.min(50, Math.max(15, ((chrome + 90) / height) * 100));
    // 180 px: the output's tab strip and status line (about 55 px), the boundary (14 px), and three rows.
    const max = Math.max(50, Math.min(85, ((height - 180) / height) * 100));
    return { min, max };
  };
  const clampCodePct = (pct: number, limits: { min: number; max: number }) => Math.min(limits.max, Math.max(limits.min, pct));
  const onCodeSplitKeyDown = (e: ReactKeyboardEvent) => {
    // The keys move the BOUNDARY (ARIA separator): Up gives the code less room, Down more.
    if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
    e.preventDefault();
    const limits = codeLimitValues();
    setCodeLimits(limits);
    setCodePct((p) => clampCodePct(p + (e.key === "ArrowUp" ? -3 : 3), limits));
  };
  const onCodeSplitPointerDown = (e: ReactPointerEvent) => {
    e.preventDefault();
    const el = paneOf();
    if (!el) return;
    const limits = codeLimitValues();
    setCodeLimits(limits);
    const move = (ev: PointerEvent) => {
      const rect = el.getBoundingClientRect();
      const pct = ((ev.clientY - rect.top) / rect.height) * 100;
      setCodePct(clampCodePct(pct, limits));
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
  };

  const status = run?.status ?? null;
  const rows = run?.rows ?? [];
  const diagnostics = run?.diagnostics ?? [];
  const seq = run?.seq ?? 0;
  const ranAt = run?.ranAt ?? null;
  /**
   * The run in flight, when nothing has landed yet: the results area names it
   * (`Running Query person…`) instead of the "not run" prose. An app that does not report
   * `runningNode` names the last landed run's node, which is the node on screen unless the user
   * just switched (both apps report it — `RunEnvelope.runningNode`).
   */
  const pending = pendingOf({
    running: run?.running ?? false,
    runningNode: run?.runningNode ?? null,
    status,
    rowsFrom: run?.rowsFrom ?? null,
  });
  const running = pending !== null;
  const runningNode = pending?.node ?? null;

  return (
    <>
      {/* Keyed by the loaded composition: a sample load is a new composition, and opens on its last node. */}
      <ComposeEditor
        key={resetKey}
        editorFlex={showOutput ? `0 0 ${codePct}%` : "1 1 auto"}
        ref={editor}
        text={text}
        onChange={onChange}
        activeLabel={activeLabel}
        onActiveLabelChange={onActiveLabelChange}
        onTargetChange={onTargetChange}
        unavailable={unavailable}
        tabs={tabs}
        nodeBarExtra={nodeBarExtra}
        editorState={editorState}
        documentId={documentId}
      />
      {!showOutput ? null : (
      <>
      {/* The code | output boundary (R14): the same handle as a left | right one, laid out flat. */}
      {/* The pane's own namespaced handle ONLY (T4c). An app's generic `.splitter` is ITS divider —
          the Cleanroom's is a vertical one with a 480 px min-height, which sized this horizontal
          boundary into a 480 px column and pushed the output out of the pane. The package's
          `.compose-splitter.splitter-horizontal` sizes it, and the viewing room's own `.splitter`
          rule declares the same width, colour and cursor, so the viewing room loses nothing. */}
      <div
        className="compose-splitter splitter-horizontal"
        role="separator"
        aria-orientation="horizontal"
        aria-label="Resize code and output (arrow keys)"
        aria-valuemin={Math.round(codeLimits.min)}
        aria-valuemax={Math.round(codeLimits.max)}
        aria-valuenow={Math.round(codePct)}
        tabIndex={0}
        onKeyDown={onCodeSplitKeyDown}
        onPointerDown={onCodeSplitPointerDown}
        ref={splitter}
        data-testid="compose-splitter"
      />
      <div className="compose-output-tabs output-tabs" style={{ flex: "1 1 0%" }} data-testid="compose-output">
        <div
          className="compose-tab-strip tab-strip"
          role="tablist"
          aria-label="Output views"
          onKeyDown={(e) => {
            const tabs: OutputTab[] = ["table", "sql"];
            const i = tabs.indexOf(outputTab);
            if (e.key === "ArrowRight") onOutputTabChange(tabs[(i + 1) % tabs.length]);
            else if (e.key === "ArrowLeft") onOutputTabChange(tabs[(i + tabs.length - 1) % tabs.length]);
            else return;
            e.preventDefault();
          }}
        >
          <button id="vr-tab-table" role="tab" aria-controls="vr-panel-table" aria-selected={outputTab === "table"} className={outputTab === "table" ? "active" : ""} onClick={() => onOutputTabChange("table")} data-testid="compose-out-tab-table">
            Output table
          </button>
          <button id="vr-tab-sql" role="tab" aria-controls="vr-panel-sql" aria-selected={outputTab === "sql"} className={outputTab === "sql" ? "active" : ""} onClick={() => onOutputTabChange("sql")} data-testid="compose-out-tab-sql">
            SQL
          </button>
        </div>
        <div className="compose-output-body output-body">
          <div className="compose-tab-panel tab-panel" id="vr-panel-table" role="tabpanel" aria-labelledby="vr-tab-table" hidden={outputTab !== "table"} data-testid="compose-out-table">
            {/* Errors and warnings of the last run, ABOVE the table — the cause is where the user is (R11). */}
            <ComposeNotice diagnostics={diagnostics} node={status?.node ?? null} />
            {/* The rows AND their footer: ONE row under the table with the pager and the run's statistics
                (owner batch 6, 2026-12-05), the way the app's own results tables state a result's size.
                The status element is the footer's statistics slot now, so it is rendered by the table (in
                every state) and no longer as a second line below it. */}
            <ResultsTable
              columns={run?.columns ?? []}
              rows={rows}
              ranAt={ranAt}
              vdResource={vdResource}
              running={running}
              runningNode={runningNode}
              progress={run?.progress ?? null}
              footer={{
                status,
                rowsFrom: run?.rowsFrom ?? null,
                pending,
                seq,
                progress: run?.progress ?? null,
                runInFlight: run?.running ?? false,
                hint:
                  status && !status.ok ? (
                    <span className="compose-rerun-hint" data-testid="compose-rerun-hint">
                      {" "}· Press {isMac ? "⌘" : "Ctrl"}+Enter to run again
                    </span>
                  ) : null,
              }}
            />
          </div>
          <div className="compose-tab-panel tab-panel" id="vr-panel-sql" role="tabpanel" aria-labelledby="vr-tab-sql" hidden={outputTab !== "sql"} data-testid="compose-out-sql">
            <SqlView sql={run?.sql ?? null} />
            {/* The three steps and the cache counters, as three collapsed steps under the SQL (R11). */}
            <HowItRan steps={run?.steps ?? null} runSeq={seq} viewKinds={run?.viewKinds ?? []} queryLabel={status?.node?.kind === "query" ? status.node.label : undefined} />
          </div>
        </div>
      </div>
      </>
      )}
    </>
  );
});
