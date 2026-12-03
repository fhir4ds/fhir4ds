import type { FlattenViewResult } from "../lib/protocol";
import { Spinner } from "./Spinner";
import { cellDiffClass, diffPopKey, diffRuns } from "../lib/runDiff";
import { ComposeNotice, ResultsTable } from "@fhir4ds/compose-ui";
import type { NoticeDiagnostic } from "@fhir4ds/compose-ui";

/**
 * REORG phase 6b: the View Definition OUTPUT — flatten table over the
 * stored viewDefs — rendered inside the CQL console's "view" panel while
 * a view editor tab is active (the col2 stacked pane is gone).
 *
 * 0.0.28 (R21/R24): the results chrome is the SHARED composer's — the same
 * notice block above the table and the same results table the composition
 * pane renders (`@fhir4ds/compose-ui`), so the classic View pane and the
 * composer are one look. What stays the Cleanroom's own: the waiting /
 * loading / empty states around it (R20: a spinner with no words read as a
 * hang) and the run-to-run cell diff highlight, which the shared table
 * supports through `cellClassName`.
 */
export function ViewOutputPanel({
  viewResult,
  runDiff,
  busy = false,
  reportsPending = false,
}: {
  viewResult: FlattenViewResult | null;
  runDiff: ReturnType<typeof diffRuns>;
  /** S32: a flatten is in flight — show the shared spinner instead of
   *  the empty-state text (no loading-text flash). */
  busy?: boolean;
  /** R20 (owner, 2026-12-03): the session holds no MeasureReports yet — the
   *  CQL evaluation has not produced any. A View over MeasureReports has
   *  nothing to run on until it does, and runs by itself when they arrive. */
  reportsPending?: boolean;
}) {
  if (reportsPending && !busy && !viewResult) {
    // Nothing is in flight and nothing CAN run yet: say so in plain words. A
    // bare spinner here read as a hang ("still don't see anything").
    return (
      <p className="pane-hint" data-testid="view-output-waiting" role="status">
        Waiting for the measure evaluation — this View reads its
        MeasureReports. The table appears here when the evaluation finishes.
      </p>
    );
  }
  if (busy && (!viewResult || !viewResult.ok)) {
    return (
      <p className="pane-hint" data-testid="view-output-loading">
        <Spinner label="flattening view" />
      </p>
    );
  }
  if (viewResult && !viewResult.ok) {
    // Real flatten failure: the SHARED notice block (severity · code — message, above
    // where the table would be), never a silent empty state that looks like "not configured".
    const diagnostics: NoticeDiagnostic[] = (viewResult.diagnostics ?? []).map((d) => ({
      code: d.code,
      severity: d.severity,
      message: d.message,
    }));
    return (
      <div data-testid="view-output-error">
        <ComposeNotice diagnostics={diagnostics.length ? diagnostics : [{ code: "flatten_error", severity: "error", message: "view flatten failed" }]} node={null} />
      </div>
    );
  }
  if (!viewResult || viewResult.columns.length === 0) {
    // PENDING/idle is still work-in-progress territory: the console
    // shows the shared spinner, never static hint text (Joel doctrine,
    // repeated): "the flatten is pending" is indistinguishable from
    // "not configured yet" to the user — a spinner communicates both.
    return (
      <p className="pane-hint" data-testid="view-output-empty">
        <Spinner label="flattening view" />
      </p>
    );
  }
  return (
    <div data-testid="output-view">
      <ResultsTable
        testId="view-table"
        columns={viewResult.columns}
        rows={viewResult.rows}
        // The shared table says nothing when nothing ran; a flatten that produced columns HAS run.
        ranAt={1}
        vdResource={null}
        cellClassName={(column, row) => {
          // The run-to-run diff keeps its own decoration (the Cleanroom's promise, not the composer's).
          if (column === "patient_id" || column === "subject") return null;
          const pid = String(row.patient_id ?? row.subject ?? "");
          const barePid = pid.replace(/^Patient\//, "");
          const dcls = cellDiffClass(runDiff, barePid, diffPopKey(column));
          return dcls ?? null;
        }}
      />
    </div>
  );
}
