import type { EditorTab } from "../../lib/editorTabs";
import { MeasurePane } from "../MeasurePane";
import { ViewPane } from "../ViewPane";
import { ComposerPane } from "../ComposerPane";
import type { ReportsProvenance } from "../../lib/protocol";
import { isSqlQueryEntry, type WorkspaceViewDefEntry } from "../../state/workspace";
import type { ComposeDocument } from "../../../../shared/compose/composeDocument";
import { ValuesetEditor } from "./ValuesetEditor";
import type { LibraryClosure } from "../../lib/libraryGraph";
import type { FlattenViewResult } from "../../lib/protocol";
import type { ParamBinding } from "../../lib/params";
import { ParameterEditor } from "./ParameterEditor";
import { PatientEditor } from "./PatientEditor";

/**
 * WORKBENCH_REORG phase 3 — per-kind tab hosts (non-library kinds).
 * The LIBRARY host is NOT here: EditorPane stays mounted beside the
 * switch (hidden while a non-library tab is active) so the Monaco
 * instance and its per-library model cache survive tab flips.
 */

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
  /* S32: view loading (flatten busy) reported to the console spinner. */
  onViewBusy?: (busy: boolean) => void;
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
  /* view */
  measureReports: Array<Record<string, unknown>> | null;
  onSql?: (sql: string | null) => void;
  onResult: (r: FlattenViewResult | null) => void;
  /* REORG 6e: settings recalc delay passed through to the view. */
  recalcMs?: number;
  /* S27: session-imported VD for this tab (nav Views > disk VD). */
  initialVd?: Record<string, unknown> | null;
  /* The stored Views-drawer entry this tab was opened from, if any. */
  storedView?: WorkspaceViewDefEntry | null;
  /* Persist an edited SQLQuery composition back into its entry. */
  onSqlQueryChange?: (doc: ComposeDocument) => void;
  /* R24: the composition's active node changed from inside the pane (a pasted Library renamed it). */
  onSqlQueryActiveNode?: (label: string) => void;
  /* R24: open this node's (by label) JSON view once — "Add Query from Library…". */
  sqlQueryOpenJsonFor?: string | null;
  onSqlQueryJsonOpened?: () => void;
  /** Where the session's MeasureReports came from (null: the measure was never evaluated). */
  reportsProvenance?: ReportsProvenance | null;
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
    case "view":
      // A stored entry that is a SQLQuery composition gets the SHARED composer pane
      // (R21/R24, `@fhir4ds/compose-ui` — the viewing room's own node surface); a
      // ViewDefinition (stored or session-imported) keeps the View pane.
      const storedView = p.storedView ?? null;
      if (isSqlQueryEntry(storedView)) {
        return (
          <ComposerPane
            entry={storedView}
            measureReports={p.measureReports}
            reportsProvenance={p.reportsProvenance ?? null}
            composeUnavailable={p.composeUnavailable ?? null}
            onChange={(doc) => p.onSqlQueryChange?.(doc)}
            recalcMs={p.recalcMs ?? 0}
            connected={p.connected}
            onBusy={p.onViewBusy}
            onActiveNodeChange={p.onSqlQueryActiveNode}
            openJsonFor={p.sqlQueryOpenJsonFor ?? null}
            onJsonOpened={p.onSqlQueryJsonOpened}
          />
        );
      }
      return (
        <ViewPane
          measure={p.measure}
          measureReports={p.measureReports}
          onSql={p.onSql}
          onResult={p.onResult}
          recalcMs={p.recalcMs}
          initialVd={p.initialVd}
          connected={p.connected}
          onBusy={p.onViewBusy}
        />
      );
    case "library":
      return null;
  }
}
