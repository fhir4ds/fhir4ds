/**
 * Results table: NULL chips, JSON-array rendering for collection columns,
 * 0-row hint naming ViewDefinition.resource filtering (design §4). No
 * resource summary here (Amendment 5, R8): the row count is the row count.
 *
 * An app that renders this table OUTSIDE the composer (the Cleanroom's
 * classic View pane over MeasureReports: one View, its own results box) passes
 * `testId` for its journeys and `cellClassName` for its own cell decoration —
 * the Cleanroom keeps its run-to-run diff highlight that way. Nothing else
 * changes: the chrome is this component's.
 */

import { Spinner } from "./Spinner";
import { runningLine, type NodeRef } from "../../shared/compose/composeStatus";

interface Props {
  columns: string[];
  rows: Array<Record<string, unknown>>;
  ranAt: number | null;
  vdResource: string | null;
  /**
   * A run is in flight and nothing has landed yet (owner, 2026-12-04). With `ranAt` null the table
   * area shows a spinner and ONE line naming what is running, instead of the "Run the view to see
   * results." prose — the slow OMOP nodes sit there for 15–35 s. The state comes from the app's own
   * run state, never from a timer.
   */
  running?: boolean;
  /** The node the pending run targets — what the running line names (`Running Query person…`). */
  runningNode?: NodeRef | null;
  /**
   * WHY a zero-row answer is empty, when the app knows it from data (the Cleanroom derives it from the
   * loaded dataset's resource-type counts — owner, 2026-12-04: a 0-row table must say why). Absent or
   * null: the generic hint below, which names the View's resource and hedges about its collections.
   */
  emptyReason?: string | null;
  /** The table's test id (default `output-table`, the composer's). */
  testId?: string;
  /** An app's own class for one cell (null/undefined: none) — the Cleanroom's diff cells. */
  cellClassName?: (column: string, row: Record<string, unknown>) => string | null | undefined;
}

function Cell({ value }: { value: unknown }) {
  if (value === null || value === undefined) {
    return <span className="compose-null-chip null-chip">null</span>;
  }
  if (typeof value === "object") {
    return <span className="compose-json-cell json-cell">{JSON.stringify(value)}</span>;
  }
  if (typeof value === "boolean") {
    return <span>{String(value)}</span>;
  }
  return <span>{String(value)}</span>;
}

export function ResultsTable({ columns, rows, ranAt, vdResource, emptyReason = null, running = false, runningNode = null, testId = "output-table", cellClassName }: Props) {
  // A run is in flight whose result is NOT the one on screen (`running` is the app's answer to that:
  // `pendingOf` in composeStatus — nothing landed yet, or the rows below belong to another node). The
  // state, not a hedge: the rows on screen are somebody else's answer, so they are not shown as this
  // one's. A RE-run of the node on screen keeps its settled line and rows (`running` is false for it;
  // `data-running` says a run is going).
  if (running) {
    return (
      <div className="compose-empty-hint empty-hint compose-running" data-testid="results-running" role="status">
        <Spinner />
        <span data-testid="results-running-line">{runningLine(runningNode)}</span>
      </div>
    );
  }
  if (!ranAt) {
    return <div className="compose-empty-hint empty-hint">Run the view to see results.</div>;
  }
  return (
    <div className="compose-table-wrap table-wrap" data-testid={testId}>
      <div className="compose-row-count row-count">
        {rows.length} row{rows.length === 1 ? "" : "s"}
      </div>
      {rows.length === 0 ? (
        <div className="compose-empty-hint empty-hint" data-testid="empty-hint">
          {emptyReason ? (
            <span data-testid="empty-result-reason">{emptyReason}</span>
          ) : (
            <>
              0 rows — no resource matches the View&apos;s resource
              {vdResource ? `="${vdResource}"` : ""}
              , or the collections it selects are empty.
            </>
          )}
        </div>
      ) : (
        <table className="compose-results results">
          <thead>
            <tr>
              {columns.map((c) => (
                <th key={c}>{c}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, i) => (
              <tr key={i}>
                {columns.map((c) => (
                  <td key={c} className={cellClassName?.(c, row) ?? undefined}>
                    <Cell value={row[c]} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
