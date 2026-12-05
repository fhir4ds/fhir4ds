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

import { useEffect, useState } from "react";
import { Spinner } from "./Spinner";
import { PagingBar } from "./PagingBar";
import { pageOf, rowsOfPage } from "../../shared/compose/paging";
import { runningLine, type NodeRef } from "../../shared/compose/composeStatus";

interface Props {
  columns: string[];
  rows: Array<Record<string, unknown>>;
  ranAt: number | null;
  vdResource: string | null;
  /**
   * A run is in flight whose result is NOT the one on screen (`pendingOf`): a node switch, or a first
   * run. The results area then shows the app's own spinner and nothing else (owner batch 4,
   * 2026-12-04: "show ONLY the app's standard spinner … no sentence, no dashed-border box" — the
   * dashed box and its one-line sentence were the composer's loading state, unlike every other
   * section of the app). The state comes from the app's own run state, never from a timer.
   */
  running?: boolean;
  /** The node the pending run targets — the spinner's accessible name (`Running Query person…`). */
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
  // The pager (owner batch 5, 2026-12-05): the rows a run returned are ONE result, shown a page at a
  // time at the same size the app's CQL and measure tables use. A new run (a new `ranAt`) starts at
  // page 1 — a page 3 of the last node's result means nothing for this one — and a page that no longer
  // exists (a smaller result) is clamped by `pageOf`.
  const [page, setPage] = useState(0);
  useEffect(() => {
    setPage(0);
  }, [ranAt]);
  const view = pageOf(rows.length, page);
  // A run is in flight whose result is NOT the one on screen (`running` is the app's answer to that:
  // `pendingOf` in composeStatus — nothing landed yet, or the rows below belong to another node). The
  // rows on screen are somebody else's answer, so they are cleared and the app's own spinner stands in
  // — the same element every other section of both apps loads with, with no sentence and no dashed
  // border (owner batch 4, 2026-12-04). The run's name lives on the spinner's accessible name, so
  // "which node is running" did not vanish with the text; the status element also carries
  // `data-pending-node`. A RE-run of the node on screen keeps its settled line and rows (`running` is
  // false for it; `data-running` says a run is going).
  if (running) {
    return (
      <div className="compose-running-state" data-testid="results-running">
        <Spinner label={runningLine(runningNode)} />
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
        <>
          <table className="compose-results results">
            <thead>
              <tr>
                {columns.map((c) => (
                  <th key={c}>{c}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rowsOfPage(rows, view).map((row, i) => (
                <tr key={`${view.page}-${i}`} data-row={view.start + i}>
                  {columns.map((c) => (
                    <td key={c} className={cellClassName?.(c, row) ?? undefined}>
                      <Cell value={row[c]} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          <PagingBar testId={testId} view={view} rowCount={rows.length} onPage={setPage} />
        </>
      )}
    </div>
  );
}
