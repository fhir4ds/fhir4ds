/**
 * Results table: NULL chips, JSON-array rendering for collection columns, and ONE footer row under the
 * table carrying the pager AND the run's statistics (owner batch 6, 2026-12-05 — the layout the app's
 * CQL and measure tables already use). No separate row-count line and no resource summary (Amendment
 * 5, R8): the size is the RESULT's size, stated once, in the footer's statistics (`Query person · 66
 * rows · ran 2.3 s`) — the same number the pager pages (`1–10 of 66`).
 *
 * The footer itself is `ResultsFooter` (shared, one implementation for both apps), rendered in every
 * state: a pending run (the spinner, whose line is empty, names the run in its accessible name, and
 * whose footer draws NO line — owner batch 8, 2026-12-05: "there is a divider that shows below the
 * spinner. can we drop the divider?"), a zero-row answer (its `empty-result-reason` sentence above,
 * the run's line below) and a settled run (pager + statistics together). The app hands the run's
 * facts in as `footer`.
 *
 * The `testId` element is this node's settled RESULT BLOCK — the table's scroll region plus its footer
 * row — so an app that scopes a lookup to it (`table.getByTestId("output-table-range")`) still finds
 * the pager, exactly as before the merge.
 *
 * An app that renders this table OUTSIDE the composer (the Cleanroom's console) passes `testId` for
 * its journeys and `cellClassName` for its own cell decoration — the Cleanroom keeps its run-to-run
 * diff highlight that way. Nothing else changes: the chrome is this component's.
 */

import { useEffect, useState } from "react";
import { Spinner } from "./Spinner";
import { ResultsFooter, type ResultsFooterProps } from "./ResultsFooter";
import { pageOf, rowsOfPage } from "../../shared/compose/paging";
import { NOT_RUN_YET, runningLine, type NodeRef } from "../../shared/compose/composeStatus";

interface Props {
  columns: string[];
  rows: Array<Record<string, unknown>>;
  ranAt: number | null;
  /**
   * The View's FHIR resource — kept on the props because both apps pass it, and no longer read: owner
   * batch 8 (2026-12-05) replaced the "no resource matches the View's resource=X" hedge with ONE short
   * line (`No matching rows.` / `No Procedure records in this dataset.`), so the type name never
   * appears in the empty state's text.
   */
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
   * What the pending run is doing with a size (a remote file's transfer): rendered BESIDE the spinner,
   * because a 27 MB download is the one pending state where "no sentence" would be a lie about what is
   * happening (owner, 2026-12-05). Null — every run that reads no remote file — renders nothing, exactly
   * as before.
   */
  progress?: string | null;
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
  /**
   * The run this table shows, as the footer states it (required: a node's results always say which run
   * they are and how big it is, in the same footer row as the pager — see `ResultsFooter`).
   */
  footer: Omit<ResultsFooterProps, "testId" | "pager">;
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

export function ResultsTable({ columns, rows, ranAt, emptyReason = null, running = false, runningNode = null, progress = null, testId = "output-table", cellClassName, footer }: Props) {
  // The pager (owner batch 5, 2026-12-05): the rows a run returned are ONE result, shown a page at a
  // time at the same size the app's CQL and measure tables use. A new run (a new `ranAt`) starts at
  // page 1 — a page 3 of the last node's result means nothing for this one — and a page that no longer
  // exists (a smaller result) is clamped by `pageOf`.
  const [page, setPage] = useState(0);
  useEffect(() => {
    setPage(0);
  }, [ranAt]);
  const view = pageOf(rows.length, page);
  const hasRows = rows.length > 0;

  // A run is in flight whose result is NOT the one on screen (`running` is the app's answer to that:
  // `pendingOf` in composeStatus — nothing landed yet, or the rows below belong to another node). The
  // rows on screen are somebody else's answer, so they are cleared and the app's own spinner stands in
  // — the same element every other section of both apps loads with, with no sentence and no dashed
  // border (owner batch 4, 2026-12-04). The run's name lives on the spinner's accessible name, so
  // "which node is running" did not vanish with the text; the status element also carries
  // `data-pending-node`. A RE-run of the node on screen keeps its settled line and rows (`running` is
  // false for it; `data-running` says a run is going). No pager and no statistics land here: nothing
  // has answered yet, so there is nothing to page and nothing to size.
  if (running) {
    return (
      <>
        <div className="compose-running-state" data-testid="results-running">
          <Spinner label={runningLine(runningNode)} />
          {progress ? (
            <span className="compose-download-progress" data-testid="compose-download-progress" title={progress}>
              {progress}
            </span>
          ) : null}
        </div>
        {/* The pending run's footer: kept for the run signal and the stable height, drawn with NO line —
            a run that has not answered has nothing to page and no size to state, so its only visible
            part used to be an empty bordered strip under the spinner (owner batch 8, 2026-12-05). */}
        <ResultsFooter {...footer} testId={testId} bare />
      </>
    );
  }
  if (!ranAt) {
    return (
      <>
        {/* Owner batch 8 (2026-12-05): ONE short line, in the same muted text the table uses — no dashed
            box, no sentence. `Not run yet.` is the phrase the status line already uses for this state. */}
        <div className="compose-empty-hint empty-hint" data-testid="empty-hint">
          {NOT_RUN_YET}
        </div>
        <ResultsFooter {...footer} testId={testId} />
      </>
    );
  }
  return (
    <div className="compose-results-block" data-testid={testId}>
      {hasRows ? (
        // The scroll region and the footer are SIBLINGS, like the app's own PaginatedTable: the pager
        // is pinned under the rows and never scrolls away with them.
        <div className="compose-table-wrap table-wrap">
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
        </div>
      ) : (
        <div className="compose-empty-hint empty-hint" data-testid="empty-hint">
          <span data-testid="empty-result-reason">{emptyReason ?? "No matching rows."}</span>
        </div>
      )}
      <ResultsFooter
        {...footer}
        testId={testId}
        // The pager exists exactly when the result on screen has rows to page: a zero-row answer has
        // nothing to page, and the 5,000-row cap is the engine's, not the pager's.
        pager={hasRows ? { view, rowCount: rows.length, onPage: setPage } : null}
      />
    </div>
  );
}
