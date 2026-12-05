/**
 * The console's ONE rule for what its Results (and SQL/CQL/AST) tabs show — R30 "whichever ran
 * last", corrected by the owner's batch 3 (2026-12-04): "why does it flash the measure results
 * still?".
 *
 * A load runs the CQL evaluation AND the View/Query that is open. The evaluation's result lands
 * first, so a console that keyed purely on "last run" rendered the measure's own table for a
 * second or two and then replaced it with the node's rows — two visible states for one load. The
 * fix is not a display delay: while a run for the open node is QUEUED (its debounce is ticking),
 * WAITING for the session's MeasureReports, or IN FLIGHT, its result has not landed yet, so the
 * console shows that node — never the evaluation. The evaluation's rows still exist for the Views
 * to read (`evalResult`); only their DISPLAY waits. When the node's run lands there is exactly one
 * settled state. With no View or Query open nothing is pending, and the evaluation renders once.
 *
 * Extracted from `App.tsx` so the rule is named in one place and pinned by a test rather than
 * living as an inline ternary in a 5,000-line component.
 */

export type ConsoleRunKind = "cql" | "node";

/** Which run the console shows: the pending node run when there is one, else whichever ran last. */
export function consoleRunKind(lastRunKind: ConsoleRunKind, nodeRunPending: boolean): ConsoleRunKind {
  return nodeRunPending ? "node" : lastRunKind;
}

/**
 * The envelope the console renders while a node run is pending: `running` is true through the whole
 * wait (queued, waiting for reports, in flight) so the status line's `data-running` never claims the
 * node is idle — and the rows/status of the last landed run stay, so nothing is blanked either.
 */
export function pendingRunEnvelope<T extends { running: boolean }>(run: T): T {
  return run.running ? run : { ...run, running: true };
}
