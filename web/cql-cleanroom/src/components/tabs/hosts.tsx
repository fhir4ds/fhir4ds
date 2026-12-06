import type { EditorTab } from "../../lib/editorTabs";
import { MeasurePane } from "../MeasurePane";
import { ComposerPane } from "../ComposerPane";
import type { ComposeConceptsInput } from "../../lib/protocol";
import type { DatasetSpec, ReportsProvenance } from "../../lib/protocol";
import type { WorkspaceViewDefEntry } from "../../state/workspace";
import type { ComposeDocument } from "../../../../shared/compose/composeDocument";
import type { NodeRef, RunEnvelope } from "@fhir4ds/compose-ui";
import { ValuesetEditor } from "./ValuesetEditor";
import type { LibraryClosure } from "../../lib/libraryGraph";
import type { ParamBinding } from "../../lib/params";
import { ParameterEditor } from "./ParameterEditor";
import { PatientEditor } from "./PatientEditor";

/**
 * WORKBENCH_REORG phase 3 — per-kind tab hosts (non-library kinds).
 * The LIBRARY host is NOT here: EditorPane stays mounted beside the
 * switch (hidden while a non-library tab is active) so the Monaco
 * instance and its per-library model cache survive tab flips.
 */

/** The envelope before the first run (never null: the console renders it as "not run yet"). */
const EMPTY_ENVELOPE: RunEnvelope = { seq: 0, running: false, ranAt: null, columns: [], rows: [], sql: null, diagnostics: [], steps: null, viewKinds: [], rowsFrom: null, status: null };

export interface TabHostProps {
  tab: EditorTab;
  /* measure */
  measure: Record<string, unknown> | null;
  onMeasureChange: (m: Record<string, unknown> | null) => void;
  measureLibs: Array<{ name: string; text: string }>;
  measureMain: { name: string; text: string };
  /* 6f: primary-library + expected-results association */
  measureMainLibraryId?: string;
  measureLibraryChoices?: Array<{ id: string; name: string }>;
  onMeasureMainLibraryChange?: (id: string) => void;
  measureClosure?: LibraryClosure;
  measureValuesetSources?: Record<string, "workspace" | "dataset">;
  measureExpectedReports?: Array<Record<string, unknown>>;
  onOpenExpected?: () => void;
  /* valueset */
  valueset: Record<string, unknown> | null;
  connected?: boolean;
  umlsReady?: boolean;
  umlsKey?: string;
  onValuesetChange: (vs: Record<string, unknown>) => void;
  /* parameter */
  params: ParamBinding[];
  onParamsChange: (next: ParamBinding[]) => void;
  /* test (Resource Builder) */
  builder: React.ReactNode;
  /* expected (TestsPane expected grid) */
  testsSlot: React.ReactNode;
  /* patient (S22c roster drill-in) */
  onPatientSaved?: (pid: string) => void;
  /* view: the shared composer pane over the workspace's canvas */
  measureReports: Array<Record<string, unknown>> | null;
  /** The workspace's loaded resources — what a `dataset` View reads (the worker stages `resources` from it). */
  dataset?: DatasetSpec | null;
  /** The session's MeasureReports are about to be replaced by a CQL evaluation (a report-reading View waits). */
  reportsPending?: boolean;
  /** The loaded data's resource types with counts — what a View's "reads" dropdown offers. */
  resourceTypeCounts?: Array<{ type: string; count: number }>;
  /**
   * The session a run's tables belong to (owner, 2026-12-04): the worker drops the held tables — and the
   * resolved concept map — when it changes, so one workspace's data never answers another's question.
   */
  remoteSession?: string;
  /**
   * The dataset's concept-map input (owner, 2026-12-05): the codes its resources carry, and the identity the
   * resolution is cached under. A run whose document declares a `source` carries it, so the derived
   * `concept_map_translations` table is guaranteed to exist before the node's SQL reads it.
   */
  concepts?: ComposeConceptsInput | null;
  /* REORG 6e: settings recalc delay passed through to the view. */
  recalcMs?: number;
  /* The workspace's canvas, when this is its tab. */
  storedView?: WorkspaceViewDefEntry | null;
  /* How many documents this workspace has loaded: the composer pane's document identity (REV-W-002). */
  composeLoadId?: number;
  /* Persist an edited SQLQuery composition back into its entry. */
  onSqlQueryChange?: (doc: ComposeDocument) => void;
  /* R24: the composition's active node changed from inside the pane (a pasted Library renamed it). */
  onSqlQueryActiveNode?: (label: string) => void;
  /* R24: open this node's (by label) JSON view once — "Add Query from Library…". */
  sqlQueryOpenJsonFor?: string | null;
  onSqlQueryJsonOpened?: () => void;
  /** Where the session's MeasureReports came from (null: the measure was never evaluated). */
  reportsProvenance?: ReportsProvenance | null;
  /** R30: the last node run (held by the App, rendered by the console) and where a new one is reported. */
  composeRun?: RunEnvelope | null;
  onComposeRun?: (envelope: RunEnvelope) => void;
  /** Owner batch 3: a run for the open node is queued/waiting/in flight (the console shows the node, not the evaluation). */
  onComposeRunPending?: (pending: boolean, node?: NodeRef | null, progress?: string | null) => void;
  /** Why composition is unavailable on this build, when it is. */
  composeUnavailable?: string | null;
}

export function TabHost(p: TabHostProps) {
  switch (p.tab.kind) {
    case "measure":
      return (
        <MeasurePane
          libraries={p.measureLibs}
          main={p.measureMain}
          measure={p.measure}
          onChange={p.onMeasureChange}
          mainLibraryId={p.measureMainLibraryId}
          libraryChoices={p.measureLibraryChoices}
          onMainLibraryChange={p.onMeasureMainLibraryChange}
          closure={p.measureClosure}
          valuesetSources={p.measureValuesetSources}
          expectedReports={p.measureExpectedReports}
          onOpenExpected={p.onOpenExpected}
          connected={p.connected}
        />
      );
    case "valueset":
      return p.valueset ? (
        <ValuesetEditor
          valueset={p.valueset}
          onChange={p.onValuesetChange}
          connected={p.connected}
          umlsReady={p.umlsReady}
          umlsKey={p.umlsKey}
        />
      ) : (
        <p className="pane-hint">valueset not found: {p.tab.resourceId}</p>
      );
    case "parameter":
      return <ParameterEditor params={p.params} onChange={p.onParamsChange} />;
    case "test":
      return <>{p.builder}</>;
    case "expected":
      return <>{p.testsSlot}</>;
    case "patient":
      return <PatientEditor patientId={p.tab.resourceId} onSaved={p.onPatientSaved} />;
    case "view": {
      // R28 (0.0.28): EVERY View and Query is edited and run in the shared pane
      // — a ViewDefinition is a View of the workspace's canvas now, so the
      // classic View pane (its JSON textarea and the Form ⇄ Raw switch) and its
      // output chrome are gone. The run's rows are the console's (R30).
      const storedView = p.storedView ?? null;
      if (!storedView) {
        return (
          <p className="pane-hint" data-testid="view-missing">
            This workspace has no Views and Queries yet — add one from the Views drawer&apos;s + menu.
          </p>
        );
      }
      return (
        <ComposerPane
          entry={storedView}
          // A load is a new pane as well as a new document: the mount key moves with it, so the
          // editors' models and the opened output view go too (REV-W-002).
          resetKey={`${storedView.id}#${p.composeLoadId ?? 0}`}
          documentId={`${storedView.id}#${p.composeLoadId ?? 0}`}
          measureReports={p.measureReports}
          dataset={p.dataset ?? null}
          reportsPending={p.reportsPending}
          resourceTypeCounts={p.resourceTypeCounts ?? []}
          remoteSession={p.remoteSession}
          concepts={p.concepts ?? null}
          reportsProvenance={p.reportsProvenance ?? null}
          composeUnavailable={p.composeUnavailable ?? null}
          onChange={(doc) => p.onSqlQueryChange?.(doc)}
          recalcMs={p.recalcMs ?? 0}
          connected={p.connected}
          onActiveNodeChange={p.onSqlQueryActiveNode}
          openJsonFor={p.sqlQueryOpenJsonFor ?? null}
          onJsonOpened={p.onSqlQueryJsonOpened}
          run={p.composeRun ?? EMPTY_ENVELOPE}
          onRunResult={(env) => p.onComposeRun?.(env)}
          onRunPending={p.onComposeRunPending}
        />
      );
    }
    case "library":
      return null;
  }
}
