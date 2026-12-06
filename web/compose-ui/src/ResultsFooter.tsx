/**
 * A View or Query's results FOOTER — ONE row under the table, the way every other results section of
 * the app states its size: the pager on the left, the run's statistics right-aligned on the same line
 * (`Query person · 66 rows · ran 2.3 s`).
 *
 * Owner batch 6, 2026-12-05: "can we put the number of rows and run stats (e.g. `Query person · 66
 * rows · ran 2.3 s`) in the table footer along with the pager like the results for the other
 * sections?" The other sections are the CQL Cleanroom's own `PaginatedTable` (the CQL evaluation and
 * the measure tables): `table` → `.table-pager` row → controls, the range, then `.table-stats` pushed
 * to the right edge by `margin-left: auto`. This is that row, for a node, in the SHARED package so
 * both apps get the same one (and `PagingBar` is the same pager).
 *
 * It is rendered in EVERY state of `ResultsTable`, never only for a row-bearing table: a pending run
 * and a zero-row answer have no pager but they still own the run's line, and the element keeps its
 * identity (`compose-status`, `role=status`, `data-run-seq`, `data-status`, `data-target`,
 * `data-kind`, `data-running`, `data-pending`, `data-pending-node`) — the journeys' run signal.
 *
 * The line is `statusLine` (`web/shared/compose/composeStatus.ts`), so the stats always describe the
 * run whose rows are on screen: the same run the pager pages. A FAILED run keeps its sentence here
 * ("… could not run. The table shows 66 rows from the last successful run of …"), in the same row's
 * statistics slot; it wraps inside the footer if it cannot fit beside the pager, and the pager never
 * moves out of the row.
 *
 * `bare` (owner batch 8, 2026-12-05: "when a view/query is loading, there is a divider that shows
 * below the spinner. can we drop the divider?") is the PENDING run's footer: the element stays — it
 * IS the run signal (`compose-status`, `data-run-seq`, `data-pending`, `data-pending-node`) and it
 * keeps the results area's height stable between loading and loaded — but it draws no line. A run
 * that has not answered has nothing to page and no size to state, so the only thing its footer could
 * put on screen was the empty row's top border: that divider under the spinner is what goes away.
 */

import type { ReactNode } from "react";
import { PagingBar } from "./PagingBar";
import type { PageView } from "../../shared/compose/paging";
import { statusLine, type PendingRun, type RowsFrom, type RunStatus } from "../../shared/compose/composeStatus";

/** The pager to render, when the result on screen has rows to page (a settled, row-bearing result). */
export interface ResultsPage {
  view: PageView;
  rowCount: number;
  onPage: (page: number) => void;
}

/** Everything a footer states about the run — the app's `RunEnvelope`, field for field. */
export interface ResultsFooterProps {
  /** The table's test id: the footer is `${testId}-footer`, the pager `${testId}-pager` and its controls. */
  testId: string;
  /** The app's last run (`statusLine`'s `ran`): null before the first. */
  status: RunStatus | null;
  /** The run whose rows the table shows; null when it shows none. */
  rowsFrom: RowsFrom | null;
  /** The run in flight whose result is NOT the one on screen (`pendingOf`): the line says nothing then. */
  pending: PendingRun | null;
  /** Counts completed runs — `data-run-seq`, the run signal the journeys wait on. */
  seq: number;
  /** A run is in flight at all (queued, waiting for reports, or executing) — `data-running`. */
  runInFlight?: boolean;
  /**
   * What the pending run is doing with a size (a remote file's transfer) — `data-pending-progress`, so a
   * reader (and a test) can say what the wait is for without the line itself carrying a sentence.
   */
  progress?: string | null;
  /** The pager; absent for a pending run and for a zero-row answer, which have nothing to page. */
  pager?: ResultsPage | null;
  /** An app's own extra after the line (the Cleanroom's "Press ⌘+Enter to run again"). */
  hint?: ReactNode;
  /**
   * The PENDING run's footer: keep the run signal, draw no line (owner batch 8). The element is
   * unchanged — same testid, same attributes — only its top border is gone, so the results area shows
   * the spinner alone instead of a spinner over an empty bordered strip.
   */
  bare?: boolean;
}

export function ResultsFooter({ testId, status, rowsFrom, pending, seq, runInFlight = false, progress = null, pager = null, hint = null, bare = false }: ResultsFooterProps) {
  return (
    <div className="compose-results-footer" data-testid={`${testId}-footer`} data-bare={bare ? "true" : undefined}>
      {pager ? <PagingBar testId={testId} view={pager.view} rowCount={pager.rowCount} onPage={pager.onPage} /> : null}
      <div
        className="compose-status"
        role="status"
        data-testid="compose-status"
        data-run-seq={seq}
        data-status={status ? (status.ok ? "ok" : "failed") : "not_run"}
        data-target={status?.node?.label ?? ""}
        data-kind={status?.node?.kind ?? ""}
        data-running={String(runInFlight)}
        /* Owner batch 4: a pending run whose result is not on screen is the spinner and NO sentence,
           so the line is empty; these say which run it is. */
        data-pending={String(pending !== null)}
        data-pending-node={pending?.node?.label ?? ""}
        data-pending-progress={progress ?? ""}
      >
        <span data-testid="compose-status-line">{statusLine(status, rowsFrom, pending)}</span>
        {hint}
      </div>
    </div>
  );
}
